/* Native boundary for DevLang's raw allocator. A query may abort only while
 * executing a read on its own worker, with no mutation or child jobs in flight.
 * Keep the allocation list and held read locks in TLS, not in the C stack
 * frame unwound by longjmp. Never jump out of a writer or a WAL replay. */
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdatomic.h>
#include <setjmp.h>
#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
#else
#include <unistd.h>
#endif

typedef struct Block {
    struct Block *prev, *next;
    size_t bytes;
    int64_t temporary;
} Block;

typedef struct {
    jmp_buf stop;
    Block *head;
    int64_t limit, used;
    void *locks[256];
    int nlocks, active;
} Scope;

static _Thread_local Scope scope;
static _Atomic int64_t used, rejected, reserved, overruns;
static int64_t ceiling, rss_limit;
static int enabled;

/* Set once, after argv decoding and before any server objects or threads. */
void dbmem_setup(int64_t total, int64_t query, int64_t rss) {
    ceiling = total;
    rss_limit = rss;
    enabled = total > 0 || query > 0 || rss > 0;
}

int64_t dbmem_used(void) { return atomic_load(&used); }
int64_t dbmem_rejected(void) { return atomic_load(&rejected); }
int64_t dbmem_limit(void) { return ceiling; }

int64_t dbmem_rss_limit(void) { return rss_limit; }
int64_t dbmem_reserved(void) { return atomic_load(&reserved); }
int64_t dbmem_overruns(void) { return atomic_load(&overruns); }

/* Current resident pages, including mapped files and runtime allocations.
 * Peak RSS (getrusage) would permanently block admission after one spike. */
int64_t dbmem_rss(void) {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS counters;
    if (!GetProcessMemoryInfo(GetCurrentProcess(), &counters, sizeof counters)) return -1;
    return (int64_t)counters.WorkingSetSize;
#else
    FILE *f = fopen("/proc/self/statm", "r");
    if (!f) return -1;
    unsigned long long pages;
    int ok = fscanf(f, "%*s %llu", &pages);
    fclose(f);
    long size = sysconf(_SC_PAGESIZE);
    return ok == 1 && size > 0 ? (int64_t)pages * size : -1;
#endif
}

static int64_t headroom(void) {
    int64_t avail = ceiling ? ceiling - dbmem_used() : INT64_MAX;
    if (rss_limit) {
        int64_t rss = dbmem_rss();
        if (rss < 0) return 0;
        if (rss_limit - rss < avail) avail = rss_limit - rss;
    }
    return avail > 0 ? avail : 0;
}

int64_t dbmem_available(void) {
    int64_t avail = headroom() - dbmem_reserved();
    return avail > 0 ? avail : 0;
}

/* Reserve at admission, never unwind a mutation or a committed Raft entry.
 * Scale the safety margin to the smaller configured limit. */
int64_t dbmem_claim(int64_t bytes, int64_t extra) {
    if (!ceiling && !rss_limit) return 0;
    int64_t cap = ceiling;
    if (!cap || (rss_limit && rss_limit < cap)) cap = rss_limit;
    int64_t spare = cap / 8;
    if (spare < 524288) spare = 524288;
    if (bytes < 0 || extra < 0 || bytes > (INT64_MAX - extra - 65536) / 12) return -1;
    int64_t charge = bytes * 12 + extra + 65536;
    int64_t old = atomic_load(&reserved);
    do {
        if (headroom() - old - spare < charge) return -1;
    } while (!atomic_compare_exchange_weak(&reserved, &old, old + charge));
    return charge;
}

void dbmem_return(int64_t bytes) {
    if (bytes > 0) atomic_fetch_sub(&reserved, bytes);
}

void dbmem_reject(void) { atomic_fetch_add(&rejected, 1); }

static void *denied(void) {
    if (scope.active) longjmp(scope.stop, 1);
    return NULL;
}

static int reserve_bytes(int64_t n) {
    if (scope.active && n > scope.limit - scope.used) return 0;
    int64_t old = atomic_load(&used);
    do {
        if (n > INT64_MAX - old) return 0;
        /* A read can be safely unwound. Give small diagnostic requests room
         * to finish even while further writes are being turned away. */
        if (scope.active && scope.limit > 65536 && ceiling && n > ceiling - old) return 0;
    } while (!atomic_compare_exchange_weak(&used, &old, old + n));
    if (ceiling && old <= ceiling && old + n > ceiling) atomic_fetch_add(&overruns, 1);
    if (scope.active) scope.used += n;
    return 1;
}

static void uncharge(size_t n, int temporary) {
    atomic_fetch_sub(&used, (int64_t)n);
    if (temporary) scope.used -= (int64_t)n;
}

void *dbmem_alloc(size_t n, int64_t zero) {
    if (!enabled) return zero ? calloc(1, n) : malloc(n);
    if (n > INT64_MAX - sizeof(Block)) return denied();
    n += sizeof(Block);
    if (!reserve_bytes((int64_t)n)) return denied();
    Block *b = zero ? calloc(1, n) : malloc(n);
    if (!b) {
        uncharge(n, scope.active);
        return denied();
    }
    b->bytes = n;
    b->temporary = scope.active;
    b->prev = NULL;
    b->next = NULL;
    if (scope.active) {
        b->next = scope.head;
        if (b->next) b->next->prev = b;
        scope.head = b;
    }
    return b + 1;
}

void dbmem_free(void *p) {
    if (!enabled || !p) { free(p); return; }
    Block *b = (Block *)p - 1;
    if (b->temporary) {
        if (b->prev) b->prev->next = b->next;
        else scope.head = b->next;
        if (b->next) b->next->prev = b->prev;
    }
    uncharge(b->bytes, b->temporary);
    free(b);
}

void *dbmem_grow(void *p, size_t n) {
    if (!enabled) return realloc(p, n);
    if (!p) return dbmem_alloc(n, 0);
    Block *b = (Block *)p - 1;
    if (n > INT64_MAX - sizeof(Block)) return denied();
    n += sizeof(Block);
    const size_t old = b->bytes;
    if (scope.active && !b->temporary) return denied();
    if (n > old && !reserve_bytes((int64_t)(n - old))) return denied();
    Block *next = realloc(b, n);
    if (!next) {
        if (n > old) uncharge(n - old, scope.active);
        return denied();
    }
    if (n < old) uncharge(old - n, next->temporary);
    next->bytes = n;
    if (next->temporary) {
        if (next->prev) next->prev->next = next;
        else scope.head = next;
        if (next->next) next->next->prev = next;
    }
    return next + 1;
}

/* Called immediately BEFORE taking a shared lock so a full stack can abort. */
void dbmem_lock(void *lock) {
    if (!enabled || !scope.active) return;
    if (scope.nlocks == 256) { denied(); return; }
    scope.locks[scope.nlocks++] = lock;
}

void dbmem_unlock(void *lock) {
    if (!enabled || !scope.active) return;
    for (int i = scope.nlocks - 1; i >= 0; --i) {
        if (scope.locks[i] == lock) {
            scope.locks[i] = scope.locks[--scope.nlocks];
            return;
        }
    }
    abort();
}

void *dbmem_pop_lock(void) {
    return scope.nlocks ? scope.locks[--scope.nlocks] : NULL;
}

/* DevLang native callables start with (adapter, context). Copy these fields
 * from the non-capturing function value without aliasing generated C types. */
int64_t dbmem_read(void *fn, int64_t arg, int64_t budget) {
    struct { int64_t (*call)(const void *, int64_t); const void *ctx; } cb;
    memcpy(&cb, fn, sizeof cb);
    if (scope.active || scope.nlocks || scope.head) abort();
    scope.limit = budget;
    scope.used = 0;
    if (setjmp(scope.stop)) {
        while (scope.head) dbmem_free(scope.head + 1);
        scope.active = 0;
        return -1;
    }
    scope.active = 1;
    const int64_t result = cb.call(cb.ctx, arg);
    scope.active = 0;
    if (scope.nlocks) abort();
    /* The response buffer is now owned by the caller. */
    while (scope.head) {
        Block *b = scope.head;
        scope.head = b->next;
        b->temporary = 0;
        b->prev = b->next = NULL;
    }
    return result;
}

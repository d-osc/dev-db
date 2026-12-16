/* TLS authenticates the server against the configured leaf certificate
 * fingerprint for that voter. Do this before sending any application bytes. */
#include <stdint.h>
#include <string.h>
#ifdef _WIN32
#define SECURITY_WIN32
#include <windows.h>
#include <security.h>
#include <schannel.h>
#include <wincrypt.h>
static int fingerprint(void *handle, unsigned char *sum) {
    SecPkgContext_ConnectionInfo info;
    if (QueryContextAttributesA((PCtxtHandle)handle, SECPKG_ATTR_CONNECTION_INFO,
                                &info) != SEC_E_OK) return 0;
    DWORD allowed = SP_PROT_TLS1_2_CLIENT;
#ifdef SP_PROT_TLS1_3_CLIENT
    allowed |= SP_PROT_TLS1_3_CLIENT;
#endif
    if (!(info.dwProtocol & allowed)) return 0;
    PCCERT_CONTEXT cert = NULL;
    DWORD n = 32;
    if (QueryContextAttributesA((PCtxtHandle)handle, SECPKG_ATTR_REMOTE_CERT_CONTEXT,
                                &cert) != SEC_E_OK || !cert) return 0;
    int ok = CertVerifyTimeValidity(NULL, cert->pCertInfo) == 0 &&
             CryptHashCertificate2(L"SHA256", 0, NULL, cert->pbCertEncoded,
                                   cert->cbCertEncoded, sum, &n) && n == 32;
    CertFreeCertificateContext(cert);
    return ok;
}
#else
#include <openssl/ssl.h>
static int fingerprint(void *handle, unsigned char *sum) {
    SSL *ssl = handle;
    if (SSL_version(ssl) < TLS1_2_VERSION) return 0;
#if OPENSSL_VERSION_NUMBER >= 0x30000000L
    X509 *cert = SSL_get1_peer_certificate(ssl);
#else
    X509 *cert = SSL_get_peer_certificate(ssl);
#endif
    if (!cert) return 0;
    unsigned int n = 0;
    int ok = X509_cmp_current_time(X509_get0_notBefore(cert)) < 0 &&
             X509_cmp_current_time(X509_get0_notAfter(cert)) > 0 &&
             X509_digest(cert, EVP_sha256(), sum, &n) == 1 && n == 32;
    X509_free(cert);
    return ok;
}
#endif

int64_t raft_verify_cert(void *session, unsigned char *pin) {
    unsigned char sum[32];
    return fingerprint(session, sum) && memcmp(sum, pin, sizeof sum) == 0;
}

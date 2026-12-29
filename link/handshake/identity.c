#include <stdint.h>
#include <string.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/x509v3.h>

static EVP_PKEY *private_key(const uint8_t *seed, size_t n) {
    return n == 32 ? EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, NULL, seed, n) : NULL;
}

int32_t shh_secret(uint8_t *out, size_t n) {
    return n == 32 && RAND_priv_bytes(out, 32) == 1;
}

int32_t shh_public(const uint8_t *seed, size_t n, uint8_t *out, size_t cap) {
    EVP_PKEY *key = private_key(seed, n);
    int ok = key && cap == 32 && EVP_PKEY_get_raw_public_key(key, out, &cap) == 1 && cap == 32;
    EVP_PKEY_free(key);
    return ok;
}

int32_t shh_digest(const uint8_t *data, size_t n, uint8_t *out, size_t cap) {
    size_t written = 0;
    return cap == 32 && EVP_Q_digest(NULL, "SHA256", NULL, data, n, out, &written) == 1 && written == 32;
}

int32_t shh_sign(const uint8_t *seed, size_t n, const uint8_t *msg, size_t len,
                 uint8_t *sig, size_t cap) {
    EVP_PKEY *key = private_key(seed, n);
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = key && ctx && cap == 64 &&
        EVP_DigestSignInit(ctx, NULL, NULL, NULL, key) == 1 &&
        EVP_DigestSign(ctx, sig, &cap, msg, len) == 1 && cap == 64;
    EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
    return ok;
}

int32_t shh_verify(const uint8_t *pub, size_t n, const uint8_t *msg, size_t len,
                   const uint8_t *sig, size_t cap) {
    if (n != 32 || cap != 64) return 0;
    EVP_PKEY *key = EVP_PKEY_new_raw_public_key(EVP_PKEY_ED25519, NULL, pub, n);
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = key && ctx && EVP_DigestVerifyInit(ctx, NULL, NULL, NULL, key) == 1 &&
        EVP_DigestVerify(ctx, sig, cap, msg, len) == 1;
    EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
    return ok;
}

static int extension(X509 *cert, int nid, const char *value) {
    X509_EXTENSION *ext = X509V3_EXT_conf_nid(NULL, NULL, nid, value);
    int ok = ext && X509_add_ext(cert, ext, -1) == 1;
    X509_EXTENSION_free(ext);
    return ok;
}

int32_t shh_leaf(const uint8_t *seed, size_t n, uint8_t *out, size_t cap) {
    EVP_PKEY *key = private_key(seed, n);
    X509 *cert = X509_new();
    X509_NAME *name = cert ? X509_get_subject_name(cert) : NULL;
    int len = 0;
    if (key && name && X509_set_version(cert, 2) &&
        ASN1_INTEGER_set(X509_get_serialNumber(cert), 1) &&
        X509_gmtime_adj(X509_getm_notBefore(cert), -60) &&
        X509_gmtime_adj(X509_getm_notAfter(cert), 365L * 86400) &&
        X509_set_pubkey(cert, key) &&
        X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC, (const unsigned char *)"shhd.invalid", -1, -1, 0) &&
        X509_set_issuer_name(cert, name) &&
        extension(cert, NID_basic_constraints, "critical,CA:FALSE") &&
        extension(cert, NID_key_usage, "critical,digitalSignature") &&
        extension(cert, NID_ext_key_usage, "serverAuth") &&
        extension(cert, NID_subject_alt_name, "DNS:shhd.invalid") &&
        X509_sign(cert, key, NULL) > 0) {
        int needed = i2d_X509(cert, NULL);
        if (needed > 0 && (size_t)needed <= cap) len = i2d_X509(cert, &out);
    }
    EVP_PKEY_free(key);
    X509_free(cert);
    return len;
}

int32_t shh_pem(uint32_t secret, const uint8_t *data, size_t n, uint8_t *out, size_t cap) {
    if (n > 8192) return 0;
    BIO *bio = BIO_new(BIO_s_mem());
    if (!bio) return 0;
    int ok;
    if (secret) {
        EVP_PKEY *key = private_key(data, n);
        ok = key && PEM_write_bio_PrivateKey(bio, key, NULL, NULL, 0, NULL, NULL) == 1;
        EVP_PKEY_free(key);
    } else {
        const uint8_t *p = data;
        X509 *cert = d2i_X509(NULL, &p, (long)n);
        ok = cert && p == data + n && PEM_write_bio_X509(bio, cert) == 1;
        X509_free(cert);
    }
    int written = ok && BIO_ctrl_pending(bio) <= cap && cap <= INT32_MAX ?
        BIO_read(bio, out, (int)cap) : 0;
    BIO_free(bio);
    return written;
}

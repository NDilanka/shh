# Linux build inputs for Blood 0.0.26. Run from the repository root.
SHELL := /bin/sh
OSSL := openssl-3.5.10
QUIC := ngtcp2-1.27.1
PREFIX := $(abspath build/pin)

.PHONY: native verify
native: build/native.ready
	mkdir -p link/quic/.native link/handshake/.native
	cp -R $(PREFIX)/include $(PREFIX)/lib link/quic/.native/
	cp -R $(PREFIX)/include $(PREFIX)/lib link/handshake/.native/

build/$(OSSL).tar.gz:
	mkdir -p build
	curl -fsSL "https://github.com/openssl/openssl/releases/download/$(OSSL)/$(OSSL).tar.gz" -o $@.part
	mv $@.part $@

build/$(QUIC).tar.gz:
	mkdir -p build
	curl -fsSL "https://github.com/ngtcp2/ngtcp2/releases/download/v1.27.1/$(QUIC).tar.gz" -o $@.part
	mv $@.part $@

verify: build/$(OSSL).tar.gz build/$(QUIC).tar.gz
	cd build && sha256sum -c ../link/quic/SHA256SUMS

build/native.ready: link/quic/SHA256SUMS link/handshake/native.mk | verify
	tar -C build -xzf build/$(OSSL).tar.gz
	cd build/$(OSSL) && ./Configure --prefix="$(PREFIX)" --libdir=lib no-shared no-tests no-docs no-apps
	$(MAKE) -C build/$(OSSL) build_libs
	$(MAKE) -C build/$(OSSL) install_dev
	tar -C build -xzf build/$(QUIC).tar.gz
	cd build/$(QUIC) && PKG_CONFIG_PATH="$(PREFIX)/lib/pkgconfig" ./configure --prefix="$(PREFIX)" --enable-lib-only --enable-static --disable-shared --with-openssl --without-gnutls --without-wolfssl
	$(MAKE) -C build/$(QUIC)
	$(MAKE) -C build/$(QUIC) install
	test -f $(PREFIX)/lib/libngtcp2_crypto_ossl.a
	touch $@

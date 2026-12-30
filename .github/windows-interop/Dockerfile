FROM debian:13-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS guest
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash iproute2 passwd procps python3 util-linux && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash shhci && chmod 700 /home/shhci
COPY wsl.conf /etc/wsl.conf
COPY udp-probe.py /opt/shh-pilot/udp-probe.py

FROM guest AS build-host
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates clang-19 curl git libssl-dev lld-19 perl pkg-config \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir /opt/blood \
    && curl -fsSL https://github.com/anomalyco/blood/releases/download/v0.0.26/blood-0.0.26-linux-x86_64.tar.gz -o /tmp/blood.tar.gz \
    && echo '48d8559540831112ae35d5699db990eec5176566eee8e3ac29505fd34e62c1e6  /tmp/blood.tar.gz' | sha256sum -c - \
    && tar -xzf /tmp/blood.tar.gz -C /opt/blood \
    && rm /tmp/blood.tar.gz
ENV PATH="/opt/blood:/usr/lib/llvm-19/bin:${PATH}" BLOOD_CC=/usr/bin/clang-19 \
    BLOOD_JOBS=2 BLOOD_DB=/var/tmp/shh-build-db BLOOD_CACHE_DIR=/var/tmp/shh-build-cache
WORKDIR /src
COPY product/ .
RUN make -j2 -f link/handshake/native.mk \
    && blood pkg fetch \
    && mkdir /out \
    && blood build remote.service.main -o /out/shhd \
    && blood build term.worker.main -o /out/shh-term-worker

FROM guest AS session
COPY --from=build-host /out/ /opt/shh/
RUN apt-get update && apt-get install -y --no-install-recommends nftables && rm -rf /var/lib/apt/lists/* \
    && ldd /opt/shh/shhd > /tmp/host-deps && ldd /opt/shh/shh-term-worker >> /tmp/host-deps \
    && ! grep -F 'not found' /tmp/host-deps && rm /tmp/host-deps \
    && printf '%s\n' 'PS1="shh-linux$ "' > /home/shhci/.bashrc \
    && printf '%s\n' '. "$HOME/.bashrc"' > /home/shhci/.bash_profile \
    && chown shhci:shhci /home/shhci/.bashrc /home/shhci/.bash_profile

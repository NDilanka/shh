FROM debian:13-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS guest
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash iproute2 passwd procps python3 util-linux && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash shhci && chmod 700 /home/shhci
COPY wsl.conf /etc/wsl.conf
COPY udp-probe.py /opt/shh-pilot/udp-probe.py

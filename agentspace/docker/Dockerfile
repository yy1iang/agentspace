FROM scratch
ADD ubuntu-base.tar.gz /
ADD packages.tar /build-packages/
RUN printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d \
    && chmod 755 /usr/sbin/policy-rc.d \
    && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends install /build-packages/*.deb \
    && rm -rf /build-packages /etc/ssh/ssh_host_* /var/log/apt/*
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8
WORKDIR /

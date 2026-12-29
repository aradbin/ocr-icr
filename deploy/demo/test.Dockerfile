# A clean Ubuntu 24.04 server for deploy/demo/test.sh: no Docker, only packages Ubuntu Server
# already has. Test only, never shipped.
FROM mirror.gcr.io/library/ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    ca-certificates curl iproute2 iptables libseccomp2 nftables procps
CMD ["sleep", "infinity"]

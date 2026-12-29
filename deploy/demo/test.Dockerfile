# A clean Ubuntu 24.04 server for deploy/demo/test.sh: no Docker, only packages Ubuntu Server
# already has. Test only, never shipped.
FROM mirror.gcr.io/library/ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    ca-certificates curl iproute2 iptables libseccomp2 nftables procps
# With cgroup v2, a Docker daemon in a container can only limit its own containers' memory and
# processes once nothing runs in the container's top cgroup (as docker:dind does it; on a real server
# systemd sees to it).
CMD ["sh", "-c", "cd /sys/fs/cgroup && if [ -f cgroup.controllers ]; then mkdir -p init && echo $$ > init/cgroup.procs && sed 's/ / +/g; s/^/+/' cgroup.controllers > cgroup.subtree_control; fi; exec sleep infinity"]

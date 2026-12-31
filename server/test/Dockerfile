# A stand-in for the real server: the same Ubuntu, systemd, SSH and Docker. It also plays the Storage Box.
FROM ubuntu:26.04
RUN apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends systemd systemd-sysv dbus openssh-server \
	docker.io docker-compose-v2 docker-buildx sshfs rsync ufw python3 iptables e2fsprogs >/dev/null
# The swap file only has to exist: a real one here would be added to your own computer. The box user cannot change owners.
RUN touch /swapfile && mkdir -p /run/sshd /root/.ssh && useradd -m box && mkdir /home/box/.ssh && chown box /home/box/.ssh
# systemd needs the newer kind of cgroups, which some computers don't give a container by themselves.
CMD ["sh", "-c", "[ -e /sys/fs/cgroup/cgroup.controllers ] || { umount -R /sys/fs/cgroup; mount -t cgroup2 cgroup2 /sys/fs/cgroup; }; exec /sbin/init"]

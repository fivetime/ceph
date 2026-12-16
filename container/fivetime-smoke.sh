#!/bin/bash
# Run in a container of the image: one mon, mgr, osd and mds on 127.0.0.1, which have to come
# up, and fivetime-smoke.py against them. An MDS or a libcephfs that does not fit the
# libceph-common of the image dies here, on start; "ceph-mds --version" does not show it.
D=/tmp/smoke; rm -rf $D; mkdir -p $D/{mon,mgr,osd,mds} /etc/ceph /var/log/ceph /var/run/ceph
FSID=$(uuidgen)
cat > /etc/ceph/ceph.conf <<C
[global]
fsid = $FSID
mon host = v2:127.0.0.1:3300
auth cluster required = none
auth service required = none
auth client required = none
osd pool default size = 1
osd pool default min size = 1
osd crush chooseleaf type = 0
mon allow pool size one = true
mon data = $D/mon
mgr data = $D/mgr
osd data = $D/osd
osd objectstore = memstore
memstore device bytes = 1073741824
mds data = $D/mds
log to file = true
mon warn on pool no redundancy = false
public addr = 127.0.0.1
cluster addr = 127.0.0.1
C
fail() { echo "FAILED: $*"; ceph -s 2>&1 | head -20; tail -n 30 /var/log/ceph/ceph-mds.a.log /var/log/ceph/ceph-mgr.x.log 2>/dev/null | grep -A12 'Caught signal' | head -40; exit 1; }
monmaptool --create --clobber --addv a '[v2:127.0.0.1:3300]' --fsid $FSID $D/monmap >/dev/null || fail monmap
ceph-mon --mkfs -i a --monmap $D/monmap >/dev/null 2>&1 && ceph-mon -i a --public-addrv '[v2:127.0.0.1:3300]' || fail mon
ceph-mgr -i x >/dev/null 2>&1 || fail mgr
U=$(uuidgen); OSD=$(ceph osd new $U) || fail "osd new"
ceph-osd -i $OSD --mkfs --osd-uuid $U >/dev/null 2>&1 && ceph-osd -i $OSD >/dev/null 2>&1 || fail osd
ceph osd pool create fsmeta 8 >/dev/null 2>&1; ceph osd pool create fsdata 8 >/dev/null 2>&1
ceph fs new smoke fsmeta fsdata >/dev/null 2>&1 || fail "fs new"
ceph-mds -i a >/dev/null 2>&1 || fail "mds start"
for i in $(seq 90); do ceph fs status 2>/dev/null | grep -q active && break; sleep 1; done
ceph fs status 2>/dev/null | grep -q active || fail "the MDS did not become active"
echo "  the MDS is active after ${i}s"
# the manager loads libcephfs for the volumes module
for i in $(seq 60); do timeout 20 ceph fs volume ls >/dev/null 2>&1 && break; sleep 2; done
timeout 20 ceph fs volume ls 2>&1 | grep -q smoke || fail "ceph fs volume ls"
echo "  the manager lists the volume"
python3 "$(dirname "$0")/fivetime-smoke.py" || fail "fivetime-smoke.py"
[ -z "$(ls /var/lib/ceph/crash 2>/dev/null | grep -v posted)" ] || fail "a daemon crashed"

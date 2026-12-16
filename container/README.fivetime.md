# `Containerfile.fivetime` — ceph v20.2.5 with three changes that are in no tentacle release

This is an **overlay** on `quay.io/ceph/ceph:v20.2.5`. That is not a shortcut:
it is the shape the changes actually have. One is mgr Python that the official
image ships verbatim, one is not a ceph change at all, and the third touches
two binaries, which are compiled and replaced (#4).

The overlay on v20.2.4 carried three fixes. Number 2 in the table below is in
v20.2.5, so this overlay no longer copies it and only checks that the base has
it. The table keeps the row for the record.

## The fixes

| # | Defect | Upstream | What it costs us | Carried how |
|---|---|---|---|---|
| 1 | `mgr/rook` joins every address of a k8s Node with `/` into `HostSpec.addr`, so `ceph nfs cluster info` cannot resolve it | [ceph/ceph#69250](https://github.com/ceph/ceph/pull/69250), merged into main 2026-09-24, **no tentacle backport** | Manila's `_get_export_ips()` calls exactly that — **the Manila NFS integration is blocked on this one defect** | cherry-pick `7ac32114d88`, 2 production files |
| 2 | `mgr/prometheus` calls `node_proxy_fullreport()` every scrape; the rook orchestrator does not implement it and mgr records a crash dump per call | [#70967](https://github.com/ceph/ceph/pull/70967) → tentacle backport [#71041](https://github.com/ceph/ceph/pull/71041), merged 2026-08-25, seven days after v20.2.4 was tagged — **in v20.2.5, retired from the overlay** | 109 crash dumps; HEALTH_ERR when archiving raced with new arrivals | cherry-pick `88a54adccf4`, 1 file — **Python half only**, see below |
| 3 | ganesha answers `OP_GET_DIR_DELEGATION` (opcode 46) with `OP_ILLEGAL`; a kernel-7.0 NFS client turns that into `EREMOTEIO` | fixed in nfs-ganesha **V9.11**; the image carries **V5.9** | ~13% of `ls` calls exit non-zero on 7.0 clients (tenant 6.8 nodes are clean) | upgrade the CentOS Storage SIG package |

| 4 | An NFS server that restarts loses the file locks of its clients, or all NFS servers have to enter a grace period for it | not upstream; branch `wip-reclaim-locks`, `doc/dev/cephfs-reclaim.rst` | several active NFS servers on one file system are not usable for clients that lock | **compiled**: `ceph-mds` and `libcephfs.so` only, see below |

### Why #4 is a build, and what it replaces

`CEPH_RECLAIM_LOCKS` is C++ in the MDS and in libcephfs, so here the overlay
does compile. The first stage of the Containerfile takes the release tarball,
copies over it the files in which this tree differs, and builds two targets
with the compiler, the flags and the cmake options of the `%build` of
`ceph.spec` for el9: `ceph-mds` and `cephfs`. The image takes these two files
and nothing else from it:

| File | Package it replaces a file of |
|---|---|
| `/usr/bin/ceph-mds` | `ceph-mds` |
| `/usr/lib64/libcephfs.so.2.0.0` | `libcephfs2` |

The monitors, the OSDs, the manager, `libceph-common` and `librados` are the
official builds. That is why the build has to follow `ceph.spec` exactly: the
MDS shares classes with `libceph-common`, and a build with other options gives
them another layout. `-DWITH_TESTS=OFF` is enough: the release is built with
the tests, `Messenger` and `Connection` have members for them
(`UNIT_TESTS_BUILT`), and an MDS built without dies in its constructor, the
manager with it as soon as it loads libcephfs. Nothing shows that before the
daemons start: `ceph-mds --version` works.

So the workflow does not only look at the files. It runs
`container/fivetime-smoke.sh` in the image before it pushes: a monitor, a
manager, an OSD and the MDS have to come up, the manager has to list the
volume (through libcephfs), and `fivetime-smoke.py` takes locks, lets the
client die, reclaims with `CEPH_RECLAIM_LOCKS` and checks who gets which lock.
Run it by hand the same way:

```console
podman run --rm --network none -v $PWD/container:/c:ro --entrypoint bash <image> /c/fivetime-smoke.sh
```

`/usr/share/ceph/fivetime/libcephfs.h` is the header that goes with this
libcephfs. The nfs-ganesha image builds against it: the `libcephfs-devel` of
the release has no `CEPH_RECLAIM_LOCKS`.

The compile is two to three hours on a GitHub runner. The list of files that
the Containerfile copies is checked against `git diff v20.2.5` by the
workflow, so that a change to another file cannot be left out unnoticed.

An MDS without the change answers `-EINVAL` to the flag, and Ganesha then
falls back to what it did before. So the MDS daemons and the NFS servers can be
moved to this image in either order.

### What #2 does *not* include

The tentacle backport is three commits. Only `88a54adccf4` is Python. The other
two — `03272001c80` and `3ddab990f00` — change `src/mgr/ActivePyModules.cc` and
would need a full ceph build.

They are the belt to the Python braces: they stop mgr recording a crash **if**
the call happens. The Python guard stops the call happening **at all**, which is
the half that removes our symptom. If the C++ half is ever needed, this overlay
is the wrong tool — build from `container/Containerfile`.

### Why the ganesha fix is a package, not a patch

Upstream fixed this a long time ago. We are on V5.9 only because that is what
the CentOS Storage SIG had built for el9s when the image was made, and `ceph`
has no version pin for it anywhere watchable — it follows the base image's
repos. So there is nothing to patch: install a newer build of the same SIG
package. `centos-release-nfs-ganesha<N>` brings both the repo definition and the
SIG signing key, which the ceph image does not otherwise carry.

`GANESHA_SIG_STREAM=9` is the default because 9.16 is the smallest jump from the
shipped 5.9 that carries the fix. `15` is the newest series and resolves just as
cleanly. Neither pulls or replaces a single ceph package — measured, not assumed:

```
Upgrading: libntirpc  nfs-ganesha  nfs-ganesha-ceph  nfs-ganesha-rados-grace
           nfs-ganesha-rados-urls  nfs-ganesha-rgw  nfs-ganesha-selinux
```

## Building

```bash
git checkout v20.2.5-fivetime
docker build -f container/Containerfile.fivetime -t ceph:local .
```

The build context is two files, not the ceph tree: `Containerfile.fivetime.dockerignore`
cuts it from roughly a gigabyte to 60 kB. Requires BuildKit, which honours a
per-Dockerfile ignore file.

The build **fails** rather than producing an image that only looks patched: it
greps for the removed slash-join, for `InternalIP`, for the node-proxy guard,
byte-compiles both files, and asserts `nfs-ganesha >= GANESHA_MIN_VERSION`.

## CI

`.github/workflows/build-fivetime-image.yml`, on push to `v20.2.5-fivetime` or
by dispatch. It builds with `--load`, **verifies the finished image, and only
then pushes** — a cache-served layer whose input changed is exactly what a
post-push check would miss.

Two tags per build:

- `ghcr.io/fivetime/ceph:v20.2.5-fivetime` — moving, for humans
- `ghcr.io/fivetime/ceph:v20.2.5-fivetime-<sha>` — pinned

**Use the pinned tag in `CephCluster.spec.cephVersion.image`.** A tag that moves
under Rook is an unplanned restart of every mon, mgr, OSD, MDS and NFS pod.

Dispatch has a guard: `workflow_dispatch` requires the workflow file on the
default branch, which means it can also be dispatched *with* the default branch
selected. `main` is ceph 21.0.0; copying its mgr Python onto a 20.2.5 image
would produce something that starts and misbehaves. The job compares the source
tree's `project(... VERSION)` against the base image tag and refuses a mismatch.

## Deploying

Changing `CephCluster.spec.cephVersion.image` makes Rook roll **the whole
cluster**. Do it deliberately, and check `ceph -s` between stages.

Afterwards the three checks that matter:

```bash
ceph nfs cluster info <name>                    # 1: must resolve, not "Cannot resolve IP for host"
ceph crash ls | tail                            # 2: no new node_proxy_fullreport entries
kubectl -n rook-ceph exec <nfs pod> -c nfs-ganesha -- ganesha.nfsd -v   # 3: >= V9.11
```

For 3, the discriminating check is not the version string but the client
behaviour: a kernel-7.0 client's `ls` in a loop should stop returning non-zero.

## Retiring this

This overlay is meant to be thrown away, and it is built to say so. Its first
build step inspects the base image and **fails** if the base already carries any
of the fixes, naming which one — copying our v20.2.5-era mgr Python onto a
newer base would otherwise overwrite a fixed file with a stale one and print
nothing:

```
ERROR: base image quay.io/ceph/ceph:v20.2.6 already carries: ceph/ceph#69250(mgr/rook)
This overlay has outlived that part. Retire it instead of rebuilding.
```

When that fires, do not delete the check. Either drop the COPY for the part
upstream has taken over, or — once **all** pass — stop building this
entirely and point `CephCluster.spec.cephVersion.image` back at the official tag.

The exit condition is one command against a candidate official image, and needs
no knowledge of which PRs merged:

```bash
docker run --rm --entrypoint bash quay.io/ceph/ceph:vX.Y.Z -c '
  grep -c "join(\[addr.address" /usr/share/ceph/mgr/rook/rook_cluster.py             # want 0
  grep -c "node-proxy is only implemented" /usr/share/ceph/mgr/prometheus/module.py  # want 1
  ganesha.nfsd -v'                                                                   # want >= V9.11
```

Nothing here needs periodic attention in the meantime. The branch is four
commits on a frozen tag: it does not track upstream, does not need rebasing, and
the image does not need rebuilding. The only work is the day it is retired.

What holds the third check back is not a Ceph code fix at all: `tentacle` pins
the Ganesha repo to `nfsganesha-5` in `container/Containerfile`, while `main`
moved to `nfsganesha-9` in #67906. Backport submitted as
[ceph/ceph#71599](https://github.com/ceph/ceph/pull/71599).

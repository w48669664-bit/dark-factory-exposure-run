# Stage 3 Exposure Service

The service uses only Python's standard library and SQLite. Its state lives in `/data/exposure.sqlite3` and survives container restarts when `/data` is mounted on persistent storage.

From this directory, build and start it with:

```sh
DOCKER_BUILDKIT=0 docker build --network=none -t exposure-stage-3 .
docker network create --driver bridge \
  --opt com.docker.network.bridge.enable_ip_masquerade=false \
  exposure-stage-3-isolated
docker volume create exposure-stage-3-data
docker run -d --name exposure-stage-3 \
  -e PORT=8080 \
  -p 127.0.0.1:8080:8080 \
  --mount source=exposure-stage-3-data,target=/data \
  --cpus=2 --memory=3g \
  --network=exposure-stage-3-isolated \
  exposure-stage-3
```

Check readiness:

```sh
ready=0
for attempt in $(seq 1 60); do
  if curl --fail --silent --max-time 2 http://127.0.0.1:8080/health; then
    ready=1
    break
  fi
  sleep 1
done
test "$ready" -eq 1
```

The service listens on `0.0.0.0:$PORT`. The dedicated bridge keeps host port publishing available while disabling IP masquerading, so the container cannot use Docker's outbound NAT. Verify readiness from the host with the `curl` command above. To stop it, run `docker stop exposure-stage-3`; run `docker start exposure-stage-3` to resume with the same volume and network.

Open http://127.0.0.1:8080/dashboard and enter the operations token from the reset or imported quarter. The page fetches data only from this service. Refresh keeps the selected ecosystem.

For offline builds, cache the python:3.12-slim base image first. Use a fresh Stage 3 volume. To continue a Stage 1 or Stage 2 quarter, transfer the JSON from GET /_test/export on the old instance to POST /_test/import on the new one. The export includes credentials and should be kept private. Keep these test endpoints on a trusted, isolated network.

Use `as_of` on deployments, exposures and the summary to read end-of-day history. After migration the first available day is the imported quarter’s highest accepted day. Native Stage 3 exports retain that boundary and all subsequent history.

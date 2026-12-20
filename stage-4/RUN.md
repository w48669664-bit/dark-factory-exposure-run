# Stage 4 Exposure Service

The service uses only Python's standard library and SQLite. Its state lives in `/data/exposure.sqlite3` and survives container restarts when `/data` is mounted on persistent storage.

From this directory, build and start it with:

```sh
DOCKER_BUILDKIT=0 docker build --network=none -t exposure-stage-4 .
docker network create --driver bridge \
  --opt com.docker.network.bridge.enable_ip_masquerade=false \
  exposure-stage-4-isolated
docker volume create exposure-stage-4-data
docker run -d --name exposure-stage-4 \
  -e PORT=8080 \
  -p 127.0.0.1:8080:8080 \
  --mount source=exposure-stage-4-data,target=/data \
  --cpus=2 --memory=3g \
  --network=exposure-stage-4-isolated \
  exposure-stage-4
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

The service listens on `0.0.0.0:$PORT`. The dedicated bridge keeps host port publishing available while disabling IP masquerading, so the container cannot use Docker's outbound NAT. Verify readiness from the host with the `curl` command above. To stop it, run `docker stop exposure-stage-4`; run `docker start exposure-stage-4` to resume with the same volume and network.

Open http://127.0.0.1:8080/dashboard and enter the operations token from the reset or imported quarter. The page fetches data only from this service. Refresh keeps the selected ecosystem.

For offline builds, cache the python:3.12-slim base image first. Use a fresh Stage 4 volume. To continue a Stage 1, 2 or 3 quarter, transfer the JSON from GET /_test/export on the old instance to POST /_test/import on the new one. The export includes credentials and should be kept private. Keep these test endpoints on a trusted, isolated network.

Use `as_of` on deployments, exposures and the summary to read end-of-day history. Add `known` to an exposure or summary query to see only corrections known by that day. For example, `/summary?as_of=3&known=5` shows day 3 as known at the end of day 5. A Stage 3 import retains its readable history and sets the earliest allowed scan and knowledge day to the imported high day. Earlier migration boundaries remain in force. Stage 4 exports retain these limits and the original acceptance order.

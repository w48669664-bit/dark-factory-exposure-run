# Stage 1 Exposure Service

The service uses only Python's standard library and SQLite. Its state lives in `/data/exposure.sqlite3` and survives container restarts when `/data` is mounted on persistent storage.

From this directory, build and start it with:

```sh
docker build -t exposure-stage-1 .
docker network create --driver bridge \
  --opt com.docker.network.bridge.enable_ip_masquerade=false \
  exposure-stage-1-isolated
docker volume create exposure-stage-1-data
docker run -d --name exposure-stage-1 \
  -e PORT=8080 \
  -p 127.0.0.1:8080:8080 \
  --mount source=exposure-stage-1-data,target=/data \
  --cpus=2 --memory=3g \
  --network=exposure-stage-1-isolated \
  exposure-stage-1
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

The service listens on `0.0.0.0:$PORT`. The dedicated bridge keeps host port publishing available while disabling IP masquerading, so the container cannot use Docker's outbound NAT. Verify readiness from the host with the `curl` command above. To stop it, run `docker stop exposure-stage-1`; run `docker start exposure-stage-1` to resume with the same volume and network.

# Stage 1 Exposure Service

The service uses only Python's standard library and SQLite. Its state lives in `/data/exposure.sqlite3` and survives container restarts when `/data` is mounted on persistent storage.

From this directory, build and start it with:

```sh
docker build -t exposure-stage-1 .
docker volume create exposure-stage-1-data
docker run -d --name exposure-stage-1 \
  -e PORT=8080 \
  -p 8080:8080 \
  --mount source=exposure-stage-1-data,target=/data \
  --cpus=2 --memory=3g \
  --network=none \
  exposure-stage-1
```

Check readiness:

```sh
curl --fail http://localhost:8080/health
```

The service listens on `0.0.0.0:$PORT`. Runtime requests require no external network access. To stop it, run `docker stop exposure-stage-1`; run `docker start exposure-stage-1` to resume with the same volume.

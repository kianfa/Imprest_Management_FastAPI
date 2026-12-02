# Production Security Rules for Redis

When running Redis in production (especially when caching authenticated user sessions/roles like `auth:user:{username}` or queuing jobs with ARQ), **Redis must never be reachable from the public internet**.

---

## Rule 1: Never Expose Port `6379` Publicly (Critical)

By default in local development (`docker-compose.yml`), we map:
```yaml
ports:
  - "6379:6379"
```
On Docker, `"6379:6379"` binds to `0.0.0.0:6379` (all network interfaces). On a public VPS, anyone on the internet could connect to `your-server-ip:6379`, read cached data, flush keys, or overwrite `role: "admin"` inside `auth:user:{username}`.

### Option A: Docker Private Network Only (Recommended for `docker compose`)
If `api` and `worker` also run inside Docker Compose on the same server, **remove `ports:` from `redis` completely**:

```yaml
services:
  redis:
    image: redis:7-alpine
    container_name: imprest_redis
    command: redis-server --requirepass ${REDIS_PASSWORD}
    # NO "ports:" section! Only containers on the same Docker network can reach redis:6379.
    restart: unless-stopped
```
Then set `REDIS_URL=redis://:${REDIS_PASSWORD}@redis:6379/0` in `.env`.

### Option B: Bind to Localhost Only (If FastAPI/ARQ run outside Docker on the VPS)
If `uvicorn` and `arq` run directly on the VPS host (outside Docker), bind Redis **strictly to `127.0.0.1`**:

```yaml
services:
  redis:
    image: redis:7-alpine
    container_name: imprest_redis
    command: redis-server --requirepass ${REDIS_PASSWORD}
    ports:
      - "127.0.0.1:6379:6379"
    restart: unless-stopped
```
Then set `REDIS_URL=redis://:${REDIS_PASSWORD}@localhost:6379/0` in `.env`.

### Verification Checklist on a Live VPS
1. Check listening sockets (`ss -tulpn | grep 6379`): must show `127.0.0.1:6379` (or Docker internal bridge only), **never** `0.0.0.0:6379` or `*:6379`.
2. Ensure your cloud firewall (UFW / AWS Security Group / Cloudflare) blocks inbound TCP `6379`.

---

## Rule 2: Require Strong Authentication & Secrets

1. **Redis Password (`--requirepass`):** Always require a strong random password on Redis in production (generated via `openssl rand -hex 32`).
2. **Strong JWT `SECRET_KEY`:** Never leave `SECRET_KEY="temporary_secret_key"` in production `.env`. `jwt.decode(...)` runs before Redis, so your JWT signing key must be a cryptographically strong random string.
3. **Never Store Passwords in Redis:** Cached auth payloads (`auth:user:{username}`) must only store non-secret identity fields (`id`, `username`, `company_id`, `role`, `is_active`), never `hashed_password`.

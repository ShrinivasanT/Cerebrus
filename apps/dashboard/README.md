# Dashboard

React + Vite + TypeScript admin dashboard (Phase 6). Plain CSS, react-router, TanStack Query and
recharts. See [docs/plans/phase-6-dashboard.md](../../docs/plans/phase-6-dashboard.md).

In production it is built by `apps/dashboard/Dockerfile` (Node 24, then unprivileged nginx) and served
at http://localhost:3000. [infra/nginx/dashboard.conf](../../infra/nginx/dashboard.conf) serves the SPA
with an `index.html` fallback and proxies `/api/*` to the control plane, so the dashboard and API share
an origin; `/api/internal/` is blocked.

```bash
make dashboard-dev      # Vite dev server on :3000, proxies /api to http://localhost:8000
make test-dashboard     # npm ci, typecheck, vitest
cd apps/dashboard && npm run build
```

Set `CONTROL_PLANE_DEV_URL` to proxy to a different control plane. The access token is kept in memory
only; the refresh token is an httpOnly cookie on `/api/auth/session`.

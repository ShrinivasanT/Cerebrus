# Dashboard image: build the SPA with Node, serve it with unprivileged nginx on :8080.
# Build context is the repository root (docker-compose.yml): docker build -f apps/dashboard/Dockerfile .

FROM node:24-alpine AS build
WORKDIR /app
COPY apps/dashboard/package.json apps/dashboard/package-lock.json ./
RUN npm ci
COPY apps/dashboard/ ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.29.3-alpine
COPY infra/nginx/dashboard.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080

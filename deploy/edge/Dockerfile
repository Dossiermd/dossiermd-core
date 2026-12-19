# The edge: Caddy serving the built web app and operator console, with the browser security
# headers each build writes, in front of the API. compose.selfhost.yml runs it on 80/443 with
# automatic HTTPS; docker-compose.yml runs it on 7401/7402 over plain HTTP for development.
# Build from the repository root: docker build -f deploy/edge/Dockerfile .

# Pinned by digest (supply-chain): Node 24, the version CI builds the apps with.
FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS build
WORKDIR /repo
# npm ci installs exactly each lock file, and --ignore-scripts runs no package's install script.
COPY shared/package.json shared/package-lock.json shared/
COPY web/package.json web/package-lock.json web/
COPY admin/package.json admin/package-lock.json admin/
RUN npm --prefix shared ci --ignore-scripts --no-audit --no-fund \
    && npm --prefix web ci --ignore-scripts --no-audit --no-fund \
    && npm --prefix admin ci --ignore-scripts --no-audit --no-fund
COPY package.json LICENSE NOTICE ./
COPY deploy/edge/browser-policy.mjs deploy/edge/
# The apps' type-check also reads these shared fixtures and data tables.
COPY tests/fixtures tests/fixtures
COPY app/data app/data
COPY shared shared
COPY web web
COPY admin admin
# Each app calls the API on its own origin, under /api.
ENV VITE_API_URL=/api
RUN npm run build:web && npm run build:admin

FROM caddy:2@sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7
COPY --from=build /repo/web/dist /srv/web
COPY --from=build /repo/web/dist-policy /etc/caddy/policy/patient
COPY --from=build /repo/admin/dist /srv/admin
COPY --from=build /repo/admin/dist-policy /etc/caddy/policy/admin
COPY deploy/edge/Caddyfile /etc/caddy/Caddyfile
# The licence and its notices travel with the image.
COPY --from=build /repo/LICENSE /repo/NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"
# The two site addresses. A bare host name gets a certificate; ":7401" serves plain HTTP.
ENV DM_APP_ADDRESS=app.example.com \
    DM_ADMIN_ADDRESS=admin.example.com

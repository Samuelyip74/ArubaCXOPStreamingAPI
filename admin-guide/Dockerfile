FROM node:22-bookworm-slim AS build
WORKDIR /src/admin-guide
COPY admin-guide/package*.json ./
RUN npm ci --no-audit --no-fund
COPY admin-guide/ ./
COPY README.md Deploy.md Runtime.md Backup.md /src/
COPY deploy/ /src/deploy/
COPY release-note/ /src/release-note/
COPY changelog/ /src/changelog/
ARG GUIDE_BASE_URL=/
RUN GUIDE_BASE_URL="$GUIDE_BASE_URL" npm run build

FROM nginx:stable-alpine AS local-guide
COPY --from=build /src/admin-guide/build /usr/share/nginx/html

FROM local-guide AS production
COPY admin-guide/nginx.conf /etc/nginx/conf.d/default.conf

FROM node:22-bookworm-slim AS build
WORKDIR /src/admin-guide
COPY admin-guide/package*.json ./
RUN npm ci --no-audit --no-fund
COPY admin-guide/ ./
COPY Deploy.md Runtime.md Backup.md /src/
RUN npm run build

FROM nginx:stable-alpine
COPY admin-guide/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/admin-guide/build /usr/share/nginx/html

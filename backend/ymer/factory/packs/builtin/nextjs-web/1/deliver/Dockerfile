# Written by Ymer Factory. Build with: docker build -t app .
FROM node:22-slim AS build
WORKDIR /app
COPY package*.json ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build && npm prune --omit=dev

FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 DATABASE_PATH=/data/app.db
COPY --from=build /app ./
RUN mkdir -p /data && chown node /data
USER node
EXPOSE 3000
VOLUME /data
CMD ["npm", "start"]

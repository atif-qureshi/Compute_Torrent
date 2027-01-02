FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --fetch-retries=10 --fetch-timeout=300000
COPY src/ ./src/
ENV SWARM_DATA_DIR=/data PORT=4001
EXPOSE 4001
CMD ["node", "src/swarm_service.js"]

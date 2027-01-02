FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400

WORKDIR /app

COPY package*.json ./
RUN npm ci --omit=dev --fetch-retries=5 --fetch-timeout=120000 --no-audit --no-fund && test -s node_modules/next/package.json

COPY . .
COPY package.json ./
RUN test -s package.json && npm run build
RUN node -e "require('node:fs').writeFileSync('package.json', JSON.stringify({name:'computetorrent-web',version:'1.0.0',private:true}))"

# Next.js writes only its own cache.
RUN mkdir -p .next/cache && chown -R node:node .next/cache
USER node

EXPOSE 3000

CMD ["node", "node_modules/next/dist/bin/next", "start", "-p", "3000"]

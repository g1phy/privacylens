FROM node:20-slim

WORKDIR /app

# Copy workspace manifests first to leverage layer caching
COPY package.json package-lock.json ./
COPY packages/shared/package.json ./packages/shared/
COPY packages/frontend/package.json ./packages/frontend/

# Install all workspace deps from the root (resolves @privacylens/shared)
RUN npm install

# Copy source after install so source changes don't bust the layer cache
COPY packages/shared/ ./packages/shared/
COPY packages/frontend/ ./packages/frontend/

WORKDIR /app/packages/frontend

EXPOSE 5173

CMD ["npm", "run", "dev"]

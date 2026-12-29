FROM node:22-bookworm-slim AS frontend
WORKDIR /build
RUN npm install --global pnpm@8.7.0
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile --ignore-scripts
COPY index.html tsconfig.json build-icons.mjs ./
COPY src/ src/
RUN pnpm build

FROM python:3.11-slim
WORKDIR /app
COPY renderer.py serve.py ./
COPY --from=frontend /build/dist/ dist/
USER nobody
EXPOSE 8081
ENTRYPOINT ["python3", "-B", "serve.py", "--host", "0.0.0.0"]

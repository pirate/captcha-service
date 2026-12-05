FROM node:22-alpine AS assets
WORKDIR /build
RUN npm install --no-audit --no-fund rrweb@2.0.0-alpha.18 esbuild@0.25.0
RUN echo 'export { record } from "rrweb";' > entry.js && npx esbuild entry.js --bundle --format=esm --outfile=rrweb.js
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.12 uvicorn==0.34.2 zstandard==0.23.0
COPY app.py .
COPY static static
COPY --from=assets /build/rrweb.js static/rrweb.js
EXPOSE 5788
CMD ["python", "app.py"]

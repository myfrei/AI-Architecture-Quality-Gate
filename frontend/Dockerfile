FROM node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4 AS build
WORKDIR /ui
COPY package.json package-lock.json ./
RUN npm ci --no-fund --no-audit --ignore-scripts
COPY tsconfig.json index.html ./
COPY src/ src/
COPY tests/ tests/
RUN npm test && npm run build

FROM nginx:stable-alpine@sha256:f0727776f9401cbf050049551a438f4a5343b007220b14c9432af54a0bb9a849
COPY --from=build /ui/dist/ /opt/archguard/
COPY --from=build /ui/node_modules/@fontsource-variable/manrope/LICENSE /opt/licenses/manrope
COPY --from=build /ui/node_modules/@fontsource/ibm-plex-mono/LICENSE /opt/licenses/ibm-plex-mono

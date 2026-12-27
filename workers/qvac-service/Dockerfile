# node:22-slim (glibc), not alpine (musl): the QVAC native runtime and its C++
# addons (rocksdb, llamacpp) are built against glibc and need libatomic/libvulkan.
FROM node:22-slim AS service

RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 libvulkan1 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY package*.json ./

# Clean the npm cache and prune unused multimodal QVAC backends + non-Linux prebuilds
# in the same layer so deleted bytes never persist in intermediate image layers.
# The trailing * also removes each backend's per-platform package
# (e.g. @qvac/diffusion-cpp-linux-x64). turbovec-ggml is kept: the
# embedding plugin uses it as its vector index.
RUN npm ci --omit=dev \
    && rm -rf \
      node_modules/@qvac/asr-ggml* \
      node_modules/@qvac/audiogen-ggml* \
      node_modules/@qvac/bci-whispercpp* \
      node_modules/@qvac/classification-ggml* \
      node_modules/@qvac/decoder-audio* \
      node_modules/@qvac/diffusion-cpp* \
      node_modules/@qvac/ocr-ggml* \
      node_modules/@qvac/translation-nmtcpp* \
      node_modules/@qvac/tts-ggml* \
      node_modules/@qvac/vla-ggml* \
      node_modules/bare-ffmpeg \
      node_modules/@qvac/llm-llamacpp/prebuilds/android-* \
      node_modules/@qvac/llm-llamacpp/prebuilds/darwin-* \
      node_modules/@qvac/llm-llamacpp/prebuilds/ios-* \
      node_modules/@qvac/llm-llamacpp/prebuilds/win32-* \
      node_modules/@qvac/embed-llamacpp/prebuilds/android-* \
      node_modules/@qvac/embed-llamacpp/prebuilds/darwin-* \
      node_modules/@qvac/embed-llamacpp/prebuilds/ios-* \
      node_modules/@qvac/embed-llamacpp/prebuilds/win32-* \
      node_modules/@qvac/turbovec-ggml/prebuilds/android-* \
      node_modules/@qvac/turbovec-ggml/prebuilds/darwin-* \
      node_modules/@qvac/turbovec-ggml/prebuilds/ios-* \
      node_modules/@qvac/turbovec-ggml/prebuilds/win32-* \
      node_modules/bare-tls/prebuilds/android-* \
      node_modules/bare-tls/prebuilds/darwin-* \
      node_modules/bare-tls/prebuilds/ios-* \
      node_modules/bare-tls/prebuilds/win32-* \
      node_modules/bare-fetch/node_modules/bare-tls/prebuilds/android-* \
      node_modules/bare-fetch/node_modules/bare-tls/prebuilds/darwin-* \
      node_modules/bare-fetch/node_modules/bare-tls/prebuilds/ios-* \
      node_modules/bare-fetch/node_modules/bare-tls/prebuilds/win32-* \
      node_modules/bare-ws/node_modules/bare-tls/prebuilds/android-* \
      node_modules/bare-ws/node_modules/bare-tls/prebuilds/darwin-* \
      node_modules/bare-ws/node_modules/bare-tls/prebuilds/ios-* \
      node_modules/bare-ws/node_modules/bare-tls/prebuilds/win32-* \
      node_modules/bare-lief/prebuilds/darwin-* \
      node_modules/bare-lief/prebuilds/win32-* \
    && npm cache clean --force

COPY . .

ENV QVAC_WORKER_PATH=/app/src/worker.slim.js
ENV QVAC_HOST=0.0.0.0

CMD ["node", "src/server.js"]

# For a server with an NVIDIA GPU (infra/docker-compose.gpu.yml). The QVAC runtime has a CUDA
# module, but not the CUDA 13 libraries that it loads. The driver comes from the host.
FROM python:3.11-slim AS cuda-libraries
RUN pip install --no-cache-dir --no-deps --target /cuda \
    nvidia-cublas==13.11.0.59 nvidia-cuda-runtime==13.5.76 nvidia-cuda-nvrtc==13.5.79

FROM service AS gpu
COPY --from=cuda-libraries /cuda/nvidia/cu13/lib /usr/local/lib/cuda
# Without a library the runtime uses the CPU and says nothing: stop the build instead.
# libcuda.so.1 is part of the driver, which only a running container has.
RUN echo /usr/local/lib/cuda > /etc/ld.so.conf.d/cuda.conf && ldconfig \
    && ldd node_modules/@qvac/fabric-linux-x64/prebuilds/linux-x64/*/libqvac-ggml-cuda.so > /tmp/ldd \
    && ! grep "not found" /tmp/ldd | grep -v "libcuda.so.1" \
    && rm /tmp/ldd

# The default image: CPU only.
FROM service

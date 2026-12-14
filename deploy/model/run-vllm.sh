#!/usr/bin/env bash
# Start vLLM on the model EC2 instance, following Lecture 12, with an API key.
#
#   export VLLM_API_KEY="$(openssl rand -hex 24)"   # keep a copy for the app's .env
#   ./run-vllm.sh
#
# The port is published on the instance, but its security group only lets the
# app instance's security group reach port 8000. The container restarts on its
# own after a reboot.
#
# The app uses Qwen2.5-0.5B-Instruct, chosen over Lecture 12's SmolLM2-135M
# by the model comparison in the README. To serve SmolLM2 instead:
#   VLLM_MODEL=HuggingFaceTB/SmolLM2-135M-Instruct ./run-vllm.sh
#
# Three settings beyond Lecture 12's command are needed with the current
# vllm-openai-cpu image (v0.35, Python 3.14) on an 8 GB m7i-flex.large:
#   --shm-size=4g             Docker's default 64 MB of shared memory made the
#                             engine crash while starting its worker process.
#   VLLM_CPU_KVCACHE_SPACE=1  caps the KV cache at 1 GB. Qwen's weights take
#                             about 3 GB as float32, and a 2 GB cache left vLLM
#                             0.01 GB short at startup. 1 GB held 20
#                             simultaneous requests in the load test.
#   --max-model-len 2048      the model's default context is far more than a
#                             referral prompt needs.
set -euo pipefail

: "${VLLM_API_KEY:?Set VLLM_API_KEY first: export VLLM_API_KEY=\$(openssl rand -hex 24)}"
MODEL="${VLLM_MODEL:-Qwen/Qwen2.5-0.5B-Instruct}"
KV_CACHE_GB="${VLLM_CPU_KVCACHE_SPACE:-1}"

docker rm -f vllm >/dev/null 2>&1 || true
docker run -d --name vllm --restart unless-stopped \
  --shm-size=4g \
  -v ~/.cache/huggingface:/root/.cache/huggingface \
  -p 8000:8000 \
  -e VLLM_API_KEY="$VLLM_API_KEY" \
  -e VLLM_CPU_KVCACHE_SPACE="$KV_CACHE_GB" \
  vllm/vllm-openai-cpu:latest-x86_64 \
  --model "$MODEL" \
  --dtype float32 \
  --max-model-len 2048 \
  --api-key "$VLLM_API_KEY"

echo "vLLM is starting with $MODEL. Follow its logs with: docker logs -f vllm"
echo "It is ready when the log shows 'Application startup complete'."

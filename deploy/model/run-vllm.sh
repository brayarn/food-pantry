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
# Three settings beyond Lecture 12's command are needed with the current
# vllm-openai-cpu image (v0.35, Python 3.14) on an 8 GB m7i-flex.large:
#   --shm-size=4g             Docker's default 64 MB of shared memory made the
#                             engine crash while starting its worker process.
#   VLLM_CPU_KVCACHE_SPACE=2  caps the KV cache at 2 GB of the 8 GB of RAM.
#   --max-model-len 2048      the model's default 8192-token context is far
#                             more than a referral prompt needs.
set -euo pipefail

: "${VLLM_API_KEY:?Set VLLM_API_KEY first: export VLLM_API_KEY=\$(openssl rand -hex 24)}"
MODEL="${VLLM_MODEL:-HuggingFaceTB/SmolLM2-135M-Instruct}"

docker rm -f vllm >/dev/null 2>&1 || true
docker run -d --name vllm --restart unless-stopped \
  --shm-size=4g \
  -v ~/.cache/huggingface:/root/.cache/huggingface \
  -p 8000:8000 \
  -e VLLM_API_KEY="$VLLM_API_KEY" \
  -e VLLM_CPU_KVCACHE_SPACE=2 \
  vllm/vllm-openai-cpu:latest-x86_64 \
  --model "$MODEL" \
  --dtype float32 \
  --max-model-len 2048 \
  --api-key "$VLLM_API_KEY"

echo "vLLM is starting with $MODEL. Follow its logs with: docker logs -f vllm"
echo "It is ready when the log shows 'Application startup complete'."

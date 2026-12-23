#!/bin/bash
# GPU TTS test: OmniVoice on CUDA with llama-server stopped (VRAM free)
VF=/home/steva/Documents/LocalAI/videofactory
LOG=$VF/gpu-tts-test.log
exec > "$LOG" 2>&1
echo "=== GPU TTS TEST $(date) ==="

find_llama() { pgrep -f "n-cpu-moe" | head -1; }
sleep 5

LL=$(find_llama)
echo "model server pid: $LL"
if [ -n "$LL" ]; then kill "$LL"; sleep 8; LL2=$(find_llama); [ -n "$LL2" ] && { kill -9 "$LL2"; sleep 5; }; fi
echo "llama stopped $(date)"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader

# kill old backend if any (avoid pkill self-match: match only the python path)
BP=$(pgrep -f "runtime/project/.venv/bin/python backend/main.py" | head -1)
[ -n "$BP" ] && { kill "$BP"; sleep 3; }

# set compute device to cuda via API-free config: env override then start fresh backend
cd "$HOME/.config/VoiceStudio/runtime/project"
setsid nohup taskset -c 0-11 env \
  OMNIVOICE_DEVICE=cuda \
  CUDA_VISIBLE_DEVICES=0 \
  HF_DEACTIVATE_ASYNC_LOAD=1 \
  OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 PYTHONUNBUFFERED=1 \
  .venv/bin/python backend/main.py >> "$VF/backend-gpu.log" 2>&1 < /dev/null &
for i in $(seq 1 36); do sleep 5; H=$(curl -s -m 2 http://localhost:3900/health 2>/dev/null); [ -n "$H" ] && { echo "backend: $H"; break; }; done

BLOB=$(readlink -f "$HOME/.cache/huggingface/hub/models--k2-fsa--OmniVoice/snapshots/"*/model.safetensors)
dd if="$BLOB" of=/dev/null bs=16M 2>/dev/null && echo "cache warm"

echo "=== GEN1 (short) start $(date) ==="
time curl -s -X POST http://localhost:3900/v1/audio/speech -H "Content-Type: application/json" \
  -d '{"model":"tts-1","voice":"alloy","input":"Знаш шта? Тесла је управо најавила нову батерију. Домет од четиристотина дванаест километара, а пуњење за само двадесет минута.","response_format":"wav"}' \
  -o "$VF/audio/gpu-test-1.wav" -w "HTTP %{http_code}, %{size_download} bytes\n"
echo "=== GEN1 done $(date) ==="

echo "=== GEN2 (long) start $(date) ==="
time curl -s -X POST http://localhost:3900/v1/audio/speech -H "Content-Type: application/json" \
  -d '{"model":"tts-1","voice":"alloy","input":"Аналистичар каже: цена батерије пала је испод сто долара по киловат-сату. То је прекретница. Електрични аутомобил постаје јефтинији од бензинца, не само у Немачкој, него и код нас, нашим путевима, у нашој клими.","response_format":"wav"}' \
  -o "$VF/audio/gpu-test-2.wav" -w "HTTP %{http_code}, %{size_download} bytes\n"
echo "=== GEN2 done $(date) ==="

echo "=== VRAM after ==="; nvidia-smi --query-gpu=memory.used --format=csv,noheader
echo "=== AER ==="; grep -E "RxErr|BadTLP" /sys/bus/pci/devices/0000:00:07.1/aer_dev_correctable /sys/bus/pci/devices/0000:00:08.1/aer_dev_correctable 2>/dev/null
echo "=== DONE $(date) ==="

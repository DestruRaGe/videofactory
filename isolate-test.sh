#!/bin/bash
# Isolation test: does OmniVoice CPU TTS crash the machine when llama-server is stopped?
VF=/home/steva/Documents/LocalAI/videofactory
LOG=$VF/isolate-test.log
exec > "$LOG" 2>&1
echo "=== ISOLATION TEST $(date) ==="

find_llama() { pgrep -f "n-cpu-moe" | head -1; }

sleep 5  # let the launching shell return cleanly

# 1. stop the Qwen model server (router on 8080 stays; it respawns on demand)
LL=$(find_llama)
echo "model server pid: $LL"
if [ -n "$LL" ]; then kill "$LL"; sleep 10; fi
LL2=$(find_llama)
if [ -n "$LL2" ]; then echo "respawned as $LL2 -> kill -9"; kill -9 "$LL2"; sleep 5; fi
echo "llama stopped $(date)"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader

# 2. ensure VoiceStudio backend is up
if ! curl -s -m 2 http://localhost:3900/health >/dev/null 2>&1; then
  echo "starting VS backend..."
  cd "$HOME/.config/VoiceStudio/runtime/project"
  setsid nohup taskset -c 0-11 env CUDA_VISIBLE_DEVICES="" HF_DEACTIVATE_ASYNC_LOAD=1 OMNIVOICE_SAFETENSORS_PREAD=1 OMP_NUM_THREADS=6 MKL_NUM_THREADS=6 PYTHONUNBUFFERED=1 .venv/bin/python backend/main.py >> "$VF/backend-headless.log" 2>&1 < /dev/null &
  for i in $(seq 1 36); do sleep 5; curl -s -m 2 http://localhost:3900/health >/dev/null 2>&1 && break; done
fi
curl -s http://localhost:3900/health; echo

# 3. warm the model cache
BLOB=$(readlink -f "$HOME/.cache/huggingface/hub/models--k2-fsa--OmniVoice/snapshots/"*/model.safetensors)
dd if="$BLOB" of=/dev/null bs=16M 2>/dev/null && echo "cache warm"

# 4. GEN1 (short text - survived before even with llama running)
echo "=== GEN1 start $(date) ==="
time curl -s -X POST http://localhost:3900/v1/audio/speech -H "Content-Type: application/json" \
  -d '{"model":"tts-1","voice":"alloy","input":"Знаш шта? Тесла је управо најавила нову батерију. Домет од четиристотина дванаест километара, а пуњење од десет до осамдесет процената за само двадесет минута.","response_format":"wav"}' \
  -o "$VF/audio/isolate-1.wav" -w "HTTP %{http_code}, %{size_download} bytes\n"
echo "=== GEN1 done $(date) ==="
echo "llama respawned during test? $(find_llama || echo no)"

# 5. GEN2 (longer text - the one that crashed the machine)
echo "=== GEN2 start $(date) ==="
time curl -s -X POST http://localhost:3900/v1/audio/speech -H "Content-Type: application/json" \
  -d '{"model":"tts-1","voice":"alloy","input":"Аналистичар каже: цена батерије пала је испод сто долара по киловат-сату. То је прекретница. Електрични аутомобил постаје јефтинији од бензинца, не само у Немачкој, него и код нас, нашим путевима, у нашој клими.","response_format":"wav"}' \
  -o "$VF/audio/isolate-2.wav" -w "HTTP %{http_code}, %{size_download} bytes\n"
echo "=== GEN2 done $(date) ==="

# 6. AER counters
echo "=== AER counters ==="
grep -E "RxErr|BadTLP|BadDLLP" /sys/bus/pci/devices/0000:00:07.1/aer_dev_correctable /sys/bus/pci/devices/0000:00:08.1/aer_dev_correctable 2>/dev/null

# 7. router health
echo "=== router ==="
curl -s -m 3 http://localhost:8080/health && echo " router ok" || echo " router down (will respawn model on next request)"
echo "=== DONE $(date) ==="

#!/usr/bin/env bash
# ./run.sh [image|video|audio|doc]...   RUNS=3 ./run.sh — быстрая проверка
set -euo pipefail
cd "$(dirname "$0")"

groups=("$@")
[[ ${#groups[@]} -gt 0 ]] || groups=(image video audio doc)
RUNS=${RUNS:-20}
RUNS_LONG=${RUNS_LONG:-10}

missing=()
for f in photo.jpg photo.heic voice.ogg doc-3.docx doc-10.docx; do
  [[ -f samples/$f ]] || missing+=("$f")
done
compgen -G 'samples/video.*' >/dev/null || missing+=("video.*")
if [[ ${#missing[@]} -gt 0 ]]; then
  echo "нет образцов в bench/samples: ${missing[*]}" >&2
  exit 1
fi

for t in image av doc; do
  docker build -q --target $t -t conveyor-bench:$t . >/dev/null
done
mkdir -p results

run() {
  local img=$1 mem=$2 cmd=$3
  docker run --rm --network none --user "$(id -u):$(id -g)" \
    --cpus 1 --memory "$mem" --memory-swap "$mem" \
    -e RUNS="$RUNS" -e RUNS_LONG="$RUNS_LONG" \
    -v "$PWD/samples:/samples:ro" -v "$PWD/results:/results" -v "$PWD/cases.sh:/cases.sh:ro" \
    conveyor-bench:$img sh /cases.sh "$cmd"
}

prep() {
  local img=$1 cmd=$2
  docker run --rm --network none --user "$(id -u):$(id -g)" \
    -v "$PWD/samples:/samples" -v "$PWD/cases.sh:/cases.sh:ro" \
    conveyor-bench:$img sh /cases.sh "$cmd"
}

[[ -f samples/derived/img-2000.jpg ]] || prep image prep-image
[[ -f samples/derived/video-720p-10s.mp4 ]] || prep av prep-video
{
  prep image info-image
  prep av info-av
} >results/samples.txt

{
  date -Iseconds
  grep -m1 'model name' /proc/cpuinfo
  echo "governor: $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)"
  uname -r
  echo "docker $(docker version --format '{{.Server.Version}}')"
  docker run --rm conveyor-bench:image sh -c 'magick -version | head -1; hyperfine --version'
  docker run --rm conveyor-bench:av sh -c 'ffmpeg -version | head -1'
  docker run --rm conveyor-bench:doc sh -c 'soffice --version; unoserver --version'
} >results/env.txt

# лимиты памяти — прил. А.4
for g in "${groups[@]}"; do
  case $g in
  image) run image 256m image ;;
  video) run av 512m video ;;
  audio) run av 256m audio ;;
  doc) run doc 512m doc ;;
  *) echo "неизвестная группа: $g" >&2; exit 1 ;;
  esac
done

python3 - <<'EOF' | tee results/summary.md
import json, math, pathlib, statistics as st

print("| замер | n | среднее, с | σ | медиана | p95 | мин | макс |")
print("|---|---|---|---|---|---|---|---|")
for p in sorted(pathlib.Path("results").glob("*.json")):
    r = json.loads(p.read_text())["results"][0]
    t = sorted(r["times"])
    p95 = t[math.ceil(0.95 * len(t)) - 1]
    cells = [r["mean"], r["stddev"] or 0, st.median(t), p95, t[0], t[-1]]
    print(f"| {r['command']} | {len(t)} | " + " | ".join(f"{x:.2f}" for x in cells) + " |")
EOF

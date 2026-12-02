#!/bin/sh
# Выполняется внутри образа conveyor-bench:*, запускает run.sh.
set -eu

S=/samples
D=/samples/derived
FF="ffmpeg -nostdin -hide_banner -loglevel error -y -filter_threads 1 -protocol_whitelist file -threads 1"
SO="soffice --headless --norestore --nolockcheck --convert-to pdf --outdir /work/out"

b() {
  name=$1
  shift
  hyperfine --style basic --time-unit second --runs "$RUNS" --warmup 1 \
    --export-json "/results/$name.json" -n "$name" "$@"
}

case $1 in
prep-image)
  mkdir -p $D
  magick $S/photo.jpg -auto-orient -resize '2000x1500^' -gravity center -extent 2000x1500 \
    -define jpeg:extent=500KB $D/img-2000.jpg
  ;;

prep-video)
  mkdir -p $D
  v=$(ls $S/video.* | head -1)
  short="if(gt(iw,ih),-2,%s)"
  long="if(gt(iw,ih),%s,-2)"
  x264="-threads 1 -c:v libx264 -preset medium -pix_fmt yuv420p -c:a aac -b:a 128k -movflags +faststart"
  # А.1: 720p — 8 МБ на 30 с, 480p — 2 МБ на 10 с
  $FF -i "$v" -t 60 -vf "scale=w='$(printf "$short" 720)':h='$(printf "$long" 720)'" \
    $x264 -b:v 2M -maxrate 2.5M -bufsize 4M $D/video-720p-60s.mp4
  $FF -i "$v" -t 10 -vf "scale=w='$(printf "$short" 480)':h='$(printf "$long" 480)'" \
    $x264 -b:v 1.4M -maxrate 1.8M -bufsize 3M $D/video-480p-10s.mp4
  $FF -i $D/video-720p-60s.mp4 -t 30 -c copy $D/video-720p-30s.mp4
  $FF -i $D/video-720p-60s.mp4 -t 10 -c copy $D/video-720p-10s.mp4
  $FF -i $S/voice.ogg -t 60 -c copy $D/voice-60s.ogg
  ;;

info-image)
  for f in $S/photo.jpg $S/photo.heic $D/img-2000.jpg; do
    magick identify -format '%f %wx%h %b\n' "$f"
  done
  ;;

info-av)
  for f in $D/voice-60s.ogg $D/*.mp4; do
    ffprobe -v error -show_entries format=duration,size,bit_rate:stream=codec_name,width,height \
      -of compact=p=0:nk=1 "$f" | tr '\n' ' '
    echo "$(basename "$f")"
  done
  ;;

image)
  w="-auto-orient -strip -resize '1280x>'"
  b jpg2000-webp1280 "magick $D/img-2000.jpg $w /work/o.webp"
  b photo-jpg-webp1280 "magick $S/photo.jpg $w /work/o.webp"
  b photo-heic-webp1280 "magick $S/photo.heic $w /work/o.webp"
  b jpg2000-avif "magick $D/img-2000.jpg -auto-orient -strip /work/o.avif"
  b jpg2000-avif-speed8 "magick $D/img-2000.jpg -auto-orient -strip -define heic:speed=8 /work/o.avif"
  ;;

video)
  mp4="-threads 1 -c:v libx264 -preset medium -crf 23 -pix_fmt yuv420p -c:a aac -b:a 128k /work/o.mp4"
  b v480-10s-mp4 "$FF -i $D/video-480p-10s.mp4 $mp4"
  b v720-30s-mp4 "$FF -i $D/video-720p-30s.mp4 $mp4"
  RUNS=$RUNS_LONG b v720-60s-mp4 "$FF -i $D/video-720p-60s.mp4 $mp4"
  b v720-10s-gif "$FF -i $D/video-720p-10s.mp4 -vf 'fps=15,scale=min(480\,iw):-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse' -threads 1 /work/o.gif"
  ;;

audio)
  b voice-mp3 "$FF -i $D/voice-60s.ogg -threads 1 -c:a libmp3lame -b:a 128k /work/o.mp3"
  ;;

doc)
  b doc3-cold --prepare 'rm -rf /work/lo-cold' \
    "$SO -env:UserInstallation=file:///work/lo-cold $S/doc-3.docx"
  b doc3-warm "$SO -env:UserInstallation=file:///work/lo $S/doc-3.docx"
  b doc10-warm "$SO -env:UserInstallation=file:///work/lo $S/doc-10.docx"

  unoserver --quiet --user-installation /work/lo-srv >/dev/null 2>&1 &
  srv=$!
  until unoconvert --convert-to pdf $S/doc-3.docx /work/out/srv.pdf 2>/dev/null; do
    kill -0 $srv || { echo "unoserver упал" >&2; exit 1; }
    sleep 1
  done
  b doc3-server "unoconvert --convert-to pdf $S/doc-3.docx /work/out/srv.pdf"
  b doc10-server "unoconvert --convert-to pdf $S/doc-10.docx /work/out/srv.pdf"

  for f in doc-3 doc-10; do
    pages=$(grep -a -c '/Type */Page[^s]' /work/out/$f.pdf || true)
    printf "%s\t%s B\t%s стр.\n" $f.docx "$(stat -c %s $S/$f.docx)" "$pages"
  done > /results/docs.txt
  ;;

*)
  echo "неизвестная группа: $1" >&2
  exit 1
  ;;
esac

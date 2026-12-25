#!/bin/bash
# usage: run.sh download|subtitle   (as root, with ./base and ./fix built)
set -euo pipefail
kind=$1
work=$PWD
src=/mnt/media
mkdir -p "$work/make" "$work/out" "$src"
box() { docker run --rm --network none --user 0 --entrypoint "" -v "$src:$src:ro" -v "$work:/work" -w /work "$IMAGE" "$@"; }
FF=/opt/silo-ffmpeg/bin/ffmpeg
length() { box /opt/silo-ffmpeg/bin/ffprobe -v error -show_entries format=duration -of csv=p=0 "$1"; }

echo "##### Sources"
box $FF -version | head -1
python3 - > make/cues.srt <<'PY'
for i in range(60):
    print(f"{i + 1}\n00:00:{i:02d},100 --> 00:00:{i:02d},900\ncue {i + 1}\n")
PY
enc=(-c:v libx264 -preset veryfast -b:v 2M -minrate 2M -maxrate 2M -bufsize 2M -g 60 -pix_fmt yuv420p -c:a aac)
inputs=(-f lavfi -i "testsrc2=s=640x360:r=30:d=60" -f lavfi -i "sine=f=440:r=48000:d=60" -i make/cues.srt -map 0 -map 1 -map 2)
box $FF -v error "${inputs[@]}" "${enc[@]}" -c:s mov_text -movflags +faststart -y make/movie.mp4
box $FF -v error "${inputs[@]}" "${enc[@]}" -c:s srt -y make/movie.mkv
cp make/movie.mp4 make/good.mp4; cp make/movie.mkv make/good.mkv
box $FF -v error -i make/movie.mp4 -map 0:v -map 0:a -c copy -y make/moov-last.mp4
python3 -I badoffset.py make/moov-last.mp4 make/damaged.mp4
ls -l make

truncate -s 256M disk.img
mkfs.ext4 -q -F -b 4096 disk.img
mount -o loop disk.img "$src"
cp make/*.mp4 make/*.mkv "$src/"; rm "$src/moov-last.mp4"; sync
umount "$src"
loop=$(losetup -f --show -r disk.img)
sectors=$(blockdev --getsz "$loop")

# 1 MiB (256 blocks) starting 40% into each movie file.
for f in movie.mp4 movie.mkv; do
  first=$(( $(stat -c %s "make/$f") * 2 / 5 / 4096 ))
  a=$(debugfs -R "bmap /$f $first" disk.img 2>/dev/null); b=$(debugfs -R "bmap /$f $((first + 255))" disk.img 2>/dev/null)
  [ $((b - a)) = 255 ] || { echo "$f: region is not contiguous"; exit 1; }
  echo "$f: file blocks $first-$((first + 255)) are device sectors $((a * 8))-$((b * 8 + 7))" >&2
  echo "$((a * 8)) 2048"
done | sort -n > ranges
echo "0 $sectors linear $loop 0" > healthy.table
at=0
while read -r start n; do
  echo "$at $((start - at)) linear $loop $at"
  echo "$start $n error"
  at=$((start + n))
done < ranges > failing.table
echo "$at $((sectors - at)) linear $loop $at" >> failing.table

device() {
  mountpoint -q "$src" && umount "$src"
  [ -e /dev/mapper/media ] && dmsetup remove --retry media
  sync; echo 3 > /proc/sys/vm/drop_caches
  dmsetup create media --readonly "$1.table"
  mount -o ro,noload /dev/mapper/media "$src"
  echo; echo "##### Device: $1"
}

device failing
dmsetup table media | sed 's/^/  /'
for f in movie.mp4 movie.mkv good.mp4 good.mkv; do
  echo "\$ cat $f"; cat "$src/$f" 2>&1 >/dev/null || true
done
if [ "$kind" = download ]; then
  for f in movie.mp4 movie.mkv damaged.mp4; do
    echo; echo "\$ ffmpeg -loglevel error -i $f -map 0:v -map 0:a -c copy raw.mp4"
    box $FF -nostdin -hide_banner -loglevel error -protocol_whitelist file -i "$src/$f" -map 0:v -map 0:a -c copy -y out/raw.mp4 && echo "exit 0, output $(length out/raw.mp4) s" || echo "exit $?"
  done
fi

one() { # version, file, state
  local v=$1 f=$2 state=$3 ext=${2##*.}
  if [ "$kind" = download ]; then
    for mode in "copy copy" "h264 aac"; do
      echo; echo "--- $v, $state device, $f, video/audio: $mode"
      rm -f out/prepared.mp4*
      # shellcheck disable=SC2086
      box ./$v "$src/$f" out/prepared.mp4 $mode 2>&1
      if [ -e out/prepared.mp4 ]; then echo "prepared duration: $(length out/prepared.mp4) s"; else echo "no prepared file"; fi
    done
  else
    local codec=subrip; [ "$ext" = mp4 ] && codec=mov_text
    echo; echo "--- $v, $state device, $f"
    mkdir -p "out/cache-$v-$f"
    box ./$v "$src/$f" "out/cache-$v-$f" "$codec" 2>&1
  fi
}
files="movie.mp4 movie.mkv good.mp4"
[ "$kind" = download ] && files="$files damaged.mp4"
for v in base fix; do for f in $files; do one $v $f failing; done; done
# The storage comes back. The subtitle caches are kept from the failing run.
device healthy
for v in base fix; do for f in movie.mp4 movie.mkv; do one $v $f healthy; done; done

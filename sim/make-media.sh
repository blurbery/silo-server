#!/usr/bin/env bash
# Makes three small disk images, mounts each as its own drive, and fills them
# with synthetic films: a test card that names the film and the file, so a
# capture shows which version is playing.
set -euo pipefail
work="$1"
font=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf
mkdir -p "$work"

for d in a b c; do
  truncate -s 300M "$work/drive-$d.img"
  mkfs.ext4 -q -L "drive-$d" "$work/drive-$d.img"
  sudo mkdir -p "/mnt/drive-$d"
  sudo mount -o loop "$work/drive-$d.img" "/mnt/drive-$d"
  sudo rmdir "/mnt/drive-$d/lost+found"
  sudo chown "$(id -u):$(id -g)" "/mnt/drive-$d"
done
sudo mkdir -p /srv/linked
sudo chown "$(id -u):$(id -g)" /srv/linked

film() { # folder title year id color width height label note
  local dir="$1" title="$2" year="$3" id="$4" color="$5" w="$6" h="$7" label="$8" note="$9"
  local base="$title ($year)"
  mkdir -p "$dir/$base"
  ffmpeg -nostdin -loglevel error -y \
    -f lavfi -i "color=c=$color:s=${w}x${h}:r=24:d=90" -f lavfi -i "sine=frequency=220:sample_rate=48000:duration=90" \
    -vf "drawtext=fontfile=$font:text='$title':fontcolor=white:fontsize=h/9:x=(w-tw)/2:y=h*0.32,drawtext=fontfile=$font:text='$label file on $note':fontcolor=white:fontsize=h/18:x=(w-tw)/2:y=h*0.52,drawtext=fontfile=$font:text='%{pts\:hms}':fontcolor=white:fontsize=h/24:x=(w-tw)/2:y=h*0.64" \
    -c:v libx264 -preset veryfast -profile:v high -level 4.0 -pix_fmt yuv420p -g 48 -crf 28 \
    -af volume=0.02 -c:a aac -b:a 96k -ac 2 -shortest -movflags +faststart \
    "$dir/$base/$base - $label.mp4"
  ffmpeg -nostdin -loglevel error -y -f lavfi -i "color=c=$color:s=600x900" -frames:v 1 \
    -vf "drawtext=fontfile=$font:text='${title% *}':fontcolor=white:fontsize=84:x=(w-tw)/2:y=330,drawtext=fontfile=$font:text='${title##* }':fontcolor=white:fontsize=84:x=(w-tw)/2:y=440" \
    "$dir/$base/poster.jpg"
  cat > "$dir/$base/movie.nfo" <<NFO
<?xml version="1.0" encoding="UTF-8"?>
<movie><title>$title</title><year>$year</year><plot>A synthetic test film.</plot><uniqueid type="tmdb" default="true">$id</uniqueid></movie>
NFO
}

A=/mnt/drive-a/Movies B=/mnt/drive-b/Movies
# Only on drive A.
film "$A" "Harbor Lights" 2001 9900001 0x1f4e79 1920 1080 1080p "drive A"
film "$A" "Cedar Lane"    2008 9900008 0x5b3a1e 1920 1080 1080p "drive A"
# One version on each drive.
for f in "Paper Mountain:2003:9900003:0x3b5d2a" "Silver Canyon:2009:9900009:0x55606b" "Glass Valley:2006:9900006:0x5a2a5d"; do
  IFS=: read -r t y i c <<<"$f"
  film "$A" "$t" "$y" "$i" "$c" 1920 1080 1080p "drive A"
  film "$B" "$t" "$y" "$i" "$c" 1280 720 720p "drive B"
done
# Only on drive B, which stays mounted. Quiet Orchard is deleted later.
film "$B" "Blue Kite"     2004 9900004 0x1d6f8a 1920 1080 1080p "drive B"
film "$B" "Quiet Orchard" 2005 9900005 0x7a5c12 1920 1080 1080p "drive B"
# A library on the system disk whose film folder is a link into drive A.
film /mnt/drive-a/linked "Linked River" 2007 9900007 0x2d6a5f 1920 1080 1080p "drive A"
ln -s "/mnt/drive-a/linked/Linked River (2007)" "/srv/linked/Linked River (2007)"
film /srv/linked "Local Meadow" 2010 9900010 0x4a6b1c 1280 720 720p "the system disk"
# A library whose root is the mount point itself: empty once unmounted.
film /mnt/drive-c "Winter Signal" 1999 9900099 0x34405c 1920 1080 1080p "drive C"
find /mnt/drive-a /mnt/drive-b /mnt/drive-c /srv/linked -name '*.mp4' -o -type l | sort

# The base, libraries and pinned FFmpeg build of Silo's own image at 238544dc3.
FROM debian:trixie-slim
RUN apt-get update -q && apt-get install -y -q --no-install-recommends ca-certificates curl \
      libass9 libbluray2 libchromaprint1 libdav1d7 libdrm2 libfontconfig1 libfreetype6 libfribidi0 libgmp10 \
      libgnutls30t64 libharfbuzz0b libmp3lame0 libopenmpt0t64 libopus0 libshaderc1 libsvtav1enc2 libtheora0 \
      libva2 libva-drm2 libvorbis0a libvorbisenc2 libvpx9 libvulkan1 libwebp7 libwebpmux3 libx264-164 \
      libx265-215 libxml2 libzimg2 libzvbi0t64 ocl-icd-libopencl1 libvpl2
RUN curl -fsSL --retry 5 -o /tmp/ff.tgz \
      https://github.com/Silo-Server/silo-ffmpeg/releases/download/v8.1.3-silo8/silo-ffmpeg-8.1.3-silo8-linux-amd64.tar.gz && \
    echo "94006c913565b6f87836387e0344d86fafdd1eac85d9cf74a84d057ff0121ea1  /tmp/ff.tgz" | sha256sum -c - && \
    tar -C /opt -xzf /tmp/ff.tgz && rm /tmp/ff.tgz && \
    if [ -d /opt/silo-ffmpeg/lib ]; then echo /opt/silo-ffmpeg/lib > /etc/ld.so.conf.d/silo-ffmpeg.conf; ldconfig; fi && \
    ! ldd /opt/silo-ffmpeg/bin/ffmpeg | grep "not found"

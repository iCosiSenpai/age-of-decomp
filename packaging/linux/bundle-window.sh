#!/bin/sh
# The launcher window's libraries for the AppImage: WebKitGTK 4.1, GTK 3 and everything they load, taken from the
# Ubuntu 22.04 the window is built on (packaging/linux/build-launcher.sh), so the window opens on a PC without them:
# SteamOS 3 has no WebKitGTK 4.1 (GitHub #51). Run in the same ubuntu:22.04 container after build-launcher.sh:
#   sh packaging/linux/bundle-window.sh <the built age-of-decomp program>
# It writes window.tar beside the program, which tools/release.py linux unpacks as the AppDir's usr/, and gives the
# program the RUNPATH $ORIGIN/usr/lib. What every PC with a desktop
# has stays the PC's own (glibc, the C++ runtime, OpenGL/EGL/Vulkan and the GPU driver, X11/xcb/Wayland, fontconfig,
# FreeType, HarfBuzz, zlib, expat): the graphics driver loads those into the window's process, and a copy older than
# the driver's would break it. Everything else is copied with its Debian copyright file, and gets RUNPATH $ORIGIN
# so the loader finds it in the folder without LD_LIBRARY_PATH (which would reach the game too).
# WebKitGTK starts its helper programs from a path fixed when it was built, /usr/lib/x86_64-linux-gnu/webkit2gtk-4.1:
# as in Tauri's own AppImage bundler, that "/usr" becomes "././" (the same length) in the library, so the helpers are
# found under the working folder, which AppRun sets to the AppDir's usr/ before the window starts.
set -eu
prog=$(readlink -f "$1")
out=$(mktemp -d)/usr
export DEBIAN_FRONTEND=noninteractive
if [ "$(id -u)" = 0 ] && command -v apt-get >/dev/null; then
    apt-get update -qq
    # librsvg2-common: GTK's SVG icons; gsettings-desktop-schemas: GTK's file chooser reads its settings schemas;
    # shared-mime-info: GdkPixbuf picks an image's loader by its MIME type
    apt-get install -y -qq --no-install-recommends patchelf file binutils libwebkit2gtk-4.1-0 librsvg2-common \
        libgdk-pixbuf2.0-bin gsettings-desktop-schemas libglib2.0-bin adwaita-icon-theme hicolor-icon-theme \
        shared-mime-info >/dev/null
fi
arch=x86_64-linux-gnu
src=/usr/lib/$arch
wk=$src/webkit2gtk-4.1
[ -x "$wk/WebKitWebProcess" ] || { echo "WebKitGTK 4.1 is not installed here" >&2; exit 1; }

# The PC's own: the C library, the C++ runtime, the GPU driver's side of OpenGL/EGL/Vulkan, the display server's
# client libraries and the font stack (the AppImage project's excludelist, the same reasoning), and OpenSSL 3, which
# only the program itself uses (update checks) and which finds the PC's certificates only where the PC built it to.
keep_system() {
    case "$1" in
        ld-linux*|libc.so.*|libm.so.*|libmvec.so.*|libdl.so.*|libpthread.so.*|librt.so.*|libutil.so.*|libresolv.so.*|\
        libanl.so.*|libnss_*|libBrokenLocale.so.*|libthread_db.so.*|libstdc++.so.*|libgcc_s.so.*|\
        libGL.so.*|libEGL.so.*|libGLX.so.*|libGLdispatch.so.*|libOpenGL.so.*|libGLESv1_CM.so.*|libGLESv2.so.*|\
        libglapi.so.*|libgbm.so.*|libdrm.so.*|libdrm_*|libvulkan.so.*|\
        libX11.so.*|libX11-xcb.so.*|libxcb.so.*|libxcb-*|libXau.so.*|libXdmcp.so.*|libxshmfence.so.*|\
        libwayland-client.so.*|libwayland-server.so.*|libwayland-egl.so.*|libwayland-cursor.so.*|\
        libfontconfig.so.*|libfreetype.so.*|libharfbuzz.so.*|libz.so.*|libexpat.so.*|libasound.so.*|\
        libuuid.so.*|libcom_err.so.*|libgpg-error.so.*|libudev.so.*|libsystemd.so.*|\
        libssl.so.*|libcrypto.so.*)
            return 0 ;;
    esac
    return 1
}

rm -rf "$out"
mkdir -p "$out/lib" "$out/share"
lib=$out/lib

# Libraries, recursively, from what each ELF file needs (ldd resolves them as this system's loader would)
copy_deps() {
    ldd "$1" | sed -n 's/^[[:space:]]*\([^[:space:]]*\) => \(\/[^[:space:]]*\) .*/\1 \2/p' | while read -r name path; do
        keep_system "$name" && continue
        [ -e "$lib/$name" ] && continue
        cp -L "$path" "$lib/$name"
        chmod 644 "$lib/$name"
        copy_deps "$lib/$name"
    done
}

# WebKit's helpers and its injected bundle keep their folder, under lib/ as under /usr/lib/$arch
mkdir -p "$lib/webkit2gtk-4.1/injected-bundle"
for f in WebKitNetworkProcess WebKitWebProcess; do
    cp -L "$wk/$f" "$lib/webkit2gtk-4.1/$f"
done
cp -L "$wk/injected-bundle/libwebkit2gtkinjectedbundle.so" "$lib/webkit2gtk-4.1/injected-bundle/"
# gdk-pixbuf's image loaders (PNG, JPEG, SVG ...) and the list of them, with paths under the working folder
pix=gdk-pixbuf-2.0/2.10.0
mkdir -p "$lib/$pix/loaders"
cp -L "$src/$pix"/loaders/*.so "$lib/$pix/loaders/"
# GTK's input method modules are left out: GTK falls back to its simple one. GIO's modules too (an empty folder:
# the PC's own are built for its newer GLib and would not load into this one).
mkdir -p "$lib/gio/modules"

copy_deps "$prog"
for f in "$lib/webkit2gtk-4.1/WebKitNetworkProcess" "$lib/webkit2gtk-4.1/WebKitWebProcess" \
         "$lib/webkit2gtk-4.1/injected-bundle/libwebkit2gtkinjectedbundle.so" "$lib/$pix/loaders"/*.so; do
    copy_deps "$f"
done

# RUNPATH: each file finds the libraries in lib/ from its own folder
for f in "$lib"/*.so*; do patchelf --set-rpath '$ORIGIN' "$f"; done
for f in "$lib/webkit2gtk-4.1/WebKitNetworkProcess" "$lib/webkit2gtk-4.1/WebKitWebProcess"; do
    patchelf --set-rpath '$ORIGIN/..' "$f"
done
patchelf --set-rpath '$ORIGIN/../..' "$lib/webkit2gtk-4.1/injected-bundle/libwebkit2gtkinjectedbundle.so"
for f in "$lib/$pix/loaders"/*.so; do patchelf --set-rpath '$ORIGIN/../../..' "$f"; done

# The helpers' fixed folder, /usr/lib/x86_64-linux-gnu/webkit2gtk-4.1, read from the working folder (usr/) as
# lib/webkit2gtk-4.1: the library's "/usr/lib/x86_64-linux-gnu/" (26 bytes) becomes "./" eleven times + "lib/"
# (also 26), so every path of the library under /usr/lib/x86_64-linux-gnu/ now starts under the working folder.
rel=./././././././././././lib/
[ ${#rel} -eq $(printf %s "/usr/lib/$arch/" | wc -c) ] || { echo "the path replacement has the wrong length" >&2; exit 1; }
for f in "$lib"/libwebkit2gtk-4.1.so.* "$lib"/libjavascriptcoregtk-4.1.so.*; do
    [ -f "$f" ] || continue
    sed -i -e "s|/usr/lib/$arch/|$rel|g" "$f"
done
grep -q "${rel}webkit2gtk-4.1" "$lib"/libwebkit2gtk-4.1.so.0 \
    || { echo "WebKitGTK's helper path was not found in the library" >&2; exit 1; }

# The loaders' list, with paths relative to the working folder (usr/). Debian keeps the tool beside the loaders.
query=$(command -v gdk-pixbuf-query-loaders || echo "$src/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders")
GDK_PIXBUF_MODULEDIR="$lib/$pix/loaders" "$query" "$lib/$pix/loaders"/*.so \
    | sed -e "s|\"$lib/|\"lib/|" > "$lib/$pix/loaders.cache"
grep -q "^\"lib/$pix/loaders/libpixbufloader-svg.so\"" "$lib/$pix/loaders.cache" \
    || { echo "gdk-pixbuf's loader list was not written" >&2; exit 1; }

# GSettings schemas (GTK's file chooser stops the program without them), compiled for this GLib
mkdir -p "$out/share/glib-2.0/schemas"
cp /usr/share/glib-2.0/schemas/*.xml "$out/share/glib-2.0/schemas/"
glib-compile-schemas "$out/share/glib-2.0/schemas"
# The MIME database, compiled (GLib reads mime.cache): GdkPixbuf asks it which loader an image needs, and an icon
# that no loader takes stops GTK. Every desktop has one, but not always in a version this GLib reads.
mkdir -p "$out/share/mime"
for f in mime.cache globs globs2 magic aliases subclasses types icons generic-icons treemagic XMLnamespaces version; do
    [ -f "/usr/share/mime/$f" ] && cp "/usr/share/mime/$f" "$out/share/mime/"
done
[ -f "$out/share/mime/mime.cache" ] || { echo "the MIME database was not found" >&2; exit 1; }
# The icons GTK draws in dialogs (the file chooser): Adwaita and the hicolor fallback, without the cursors (the PC's)
mkdir -p "$out/share/icons"
cp -a /usr/share/icons/Adwaita /usr/share/icons/hicolor "$out/share/icons/"
rm -rf "$out/share/icons"/*/cursors "$out/share/icons"/*/512x512 "$out/share/icons"/*/256x256
for d in "$out/share/icons"/*/; do gtk-update-icon-cache -q -f "$d" 2>/dev/null || true; done

# The package a file belongs to. dpkg knows a file by the path its package names, and for some of Ubuntu 22.04's that is
# /lib/... although /lib is a link to /usr/lib: up to 0.4.9 those (libbz2, libcap2, libdbus, libkeyutils, liblzma,
# libpcre3, libselinux) came without their licence files, and nothing said so. So both paths are asked for, of the name
# the program loads and of the file behind it.
owner() {
    for p in "$1" "$(readlink -f "$1")"; do
        for q in "$p" "${p#/usr}" "/usr$p"; do
            o=$(dpkg -S "$q" 2>/dev/null | grep -v '^diversion ' | head -n 1 | cut -d: -f1 | cut -d, -f1)
            [ -n "$o" ] && { echo "$o"; return 0; }
        done
    done
    return 1
}
# The Debian copyright file of every package a copied file comes from (licences: LGPL, BSD, MIT, ...); a file without an
# owner, or an owner without a licence file, stops the release. libraries.txt says which package each file is from
# (tools/release.py reads it).
mkdir -p "$out/share/licenses"
find "$lib" -type f ! -name loaders.cache | sort > "$out/files.txt"
while read -r f; do
    name=$(basename "$f")
    path=$(find /usr/lib -name "$name" -print -quit 2>/dev/null)
    package=$([ -z "$path" ] || owner "$path") || package=
    [ -n "$package" ] || { echo "no package owns $name (${path:-not found in /usr/lib}): its licence is unknown" >&2; exit 1; }
    echo "${f#"$out/"} $package"
done < "$out/files.txt" > "$out/share/licenses/libraries.txt"
rm "$out/files.txt"
cut -d' ' -f2 "$out/share/licenses/libraries.txt" | sort -u > "$out/share/licenses/packages.txt"
for p in $(cat "$out/share/licenses/packages.txt") gsettings-desktop-schemas adwaita-icon-theme hicolor-icon-theme \
         libgtk-3-common shared-mime-info; do
    [ -f "/usr/share/doc/$p/copyright" ] || { echo "$p has no licence file in /usr/share/doc/$p" >&2; exit 1; }
    cp "/usr/share/doc/$p/copyright" "$out/share/licenses/$p.copyright"
done
# Package, version, and the Ubuntu source package and version each was built from (its source, for the LGPL)
dpkg-query -W -f '${Package} ${Version} ${source:Package} ${source:Version}\n' $(cat "$out/share/licenses/packages.txt") \
    gsettings-desktop-schemas adwaita-icon-theme hicolor-icon-theme libgtk-3-common shared-mime-info \
    > "$out/share/licenses/packages.txt"
cat > "$out/share/licenses/README.txt" <<'EOF2'
The launcher's window in this AppImage uses WebKitGTK 4.1, GTK 3 and the libraries they load, copied unmodified from
Ubuntu 22.04's packages (only their library search path is set, and WebKitGTK's helper path made relative), so that it
opens on a PC without them. Each <package>.copyright here is that package's licence file, and libraries.txt says which
package each file is from. packages.txt lists every package with its version and the Ubuntu source package and version it was built from: the source of each is at
https://launchpad.net/ubuntu/+source/<source package>/<source version>.
EOF2
patchelf --set-rpath '$ORIGIN/usr/lib' "$prog"
tar -C "$out" -cf "$(dirname "$prog")/window.tar" --owner=0 --group=0 .
echo "window libraries: $(find "$lib" -type f | wc -l) files, $(du -sm "$out" | cut -f1) MiB, in $(dirname "$prog")/window.tar"
rm -rf "$(dirname "$out")"

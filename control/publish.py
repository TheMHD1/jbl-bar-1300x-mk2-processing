"""Refresh our own script add-on, with integrity checks and no Kodi restart."""

import hashlib, ugoos, install_kodi


def publish():
    folder = install_kodi.REMOTE + "/addons/" + install_kodi.ADDON
    for f in install_kodi.FILES:
        data = (install_kodi.HOME / "kodi" / install_kodi.ADDON / f).read_bytes()
        h = hashlib.sha256(data).hexdigest()
        dest = folder + "/" + f
        ugoos.run(
            f'set -eu; umask 077; test -f {dest}; tmp=$(mktemp {dest}.install-XXXXXX); cat >"$tmp"; test "$(sha256sum "$tmp" | cut -d" " -f1)" = {h}; mv "$tmp" {dest}',
            data,
        )
    marker = "/storage/.kodi/temp/jbl1300x-selftest.txt"
    ugoos.run("if test -e " + marker + "; then rm " + marker + "; fi")
    install_kodi.check()


if __name__ == "__main__":
    publish()

# 1080p-Telesync-LMHD-SoftSub

## Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv

Downloaded in **one single GitHub Actions runner run** (13m 06s, all steps green):

- Run: https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/actions/runs/51682978778
- Release (download the 5 parts from here): https://github.com/lLeMatl/1080p-Telesync-LMHD-SoftSub/releases/tag/dl-20261224231058-51682978778
- File size: 7,704,463,283 bytes (7,347.55 MiB / 7.175 GiB)
- SHA256 (original .mkv): `94e17e30159aedcb81e25367ed7c815e9ea4e2ff54274846be47e7cd940de8e2`

The file is larger than GitHub's 2 GiB per-asset limit, so it was split into
5 parts (`...mkv.part000` … `...mkv.part004`). Reassemble them in order:

```bash
cat Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part000 \
    Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part001 \
    Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part002 \
    Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part003 \
    Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part004 \
  > Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv
sha256sum Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv
```

Windows (cmd):

```bat
copy /b Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part000+Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part001+Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part002+Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part003+Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv.part004 Avengers.Doomsday.2026.1080p.WEB-DL.LMHD.SoftSub.MarvelVerse.mkv
```

A backup copy is also available as the workflow artifact
`Avengers-Doomsday-2026-1080p-LMHD-SoftSub` on the run page above (7-day retention).

Workflow: `.github/workflows/download.yml` (aria2 16-connection download on
`ubuntu-latest`, EBML/MKV header verification, SHA256, automatic split +
GitHub Release publish — all in one run).

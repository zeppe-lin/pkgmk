# NEWS

## pkgmk 5.47 — 2026-11-29

### Archive integrity

* Stage new package archives on the package filesystem and publish them only
  after successful archive creation and footprint validation.
* Preserve existing archives when a rebuild fails, and keep complete builds
  rejected by the footprint check outside the installable cache path.
* Validate cached archives before reuse; rebuild when validation fails instead
  of treating a fresh timestamp as proof of a successful build.
* Handle errors from footprint generation and comparison separately from
  ordinary footprint mismatches.

### Maintainer workflow

* Preserve explicit acceptance of a footprint-rejected build with
  `pkgmk -uf`, without requiring another build.
* Refuse to update footprints from archives older than or as old as the
  Pkgfile or existing source files. Preserve the archive's original
  modification time when accepting a footprint.
* Remove rejected archives as part of `pkgmk -c`.

### Tests and documentation

* Add isolated archive lifecycle regression tests covering failed builds,
  interruptions, cache reuse, footprint acceptance, and stale build inputs.
* Document archive publication, cache validation, and the updated footprint
  acceptance workflow in `pkgmk(8)`.

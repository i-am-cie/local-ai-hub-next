# Vendored frontend assets

Swagger UI and ReDoc are served locally from `/static/vendor` (no CDN origins)
for the API docs pages. The exact versions, sources, licenses and SHA-256
checksums are tracked in `scripts/vendor_manifest.json`; run
`python scripts/check_vendor.py` (also part of CI) to verify the files.

| File | Package | Version | License |
| --- | --- | --- | --- |
| `swagger-ui-bundle.js` | swagger-ui-dist | 5.17.14 | Apache-2.0 |
| `swagger-ui.css` | swagger-ui-dist | 5.17.14 | Apache-2.0 |
| `favicon-32x32.png` | swagger-ui-dist | 5.17.14 | Apache-2.0 |
| `redoc.standalone.js` | redoc | 2.1.5 | MIT |

License texts are bundled next to the scripts as `swagger-ui-bundle.js.LICENSE.txt`
and `redoc.standalone.js.LICENSE.txt`.

## Updating

1. Download the new file from the upstream package (unpkg/GitHub release) and
   fetch the matching upstream LICENSE.
2. Update the version, source URL and SHA-256 in `scripts/vendor_manifest.json`
   and the table above.
3. Run `python scripts/check_vendor.py` and the test suite.
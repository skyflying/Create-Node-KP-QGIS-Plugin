# Changelog

## 2.0.1

- Excel report: use `html.escape`, which avoids a false alarm in the security scan of plugins.qgis.org. Results are the same as in 2.0.

## 2.0

### Results that differ from 1.0.1
- **3D length** is accumulated at full precision. 1.0.1 rounded every segment first, which lost length at intervals of 10 m or more.
- **KP** is measured along the line. 1.0.1 looked it up by nearest point, which was wrong on self-crossing and closed lines.
- **Distance** is the along-line length since the previous node, so it adds up to KP. It used to be the straight distance between nodes.
- **Decimals**: lengths, KP, Easting, Northing and Elevation use one setting (default 3). KP is no longer rounded to whole metres.
- **Parts of a multipart line** share one continuous KP. Gaps are reported and not counted. Turn on *Restart KP at every part of a multipart line* for the 1.0.1 behaviour; the output then has a `Part_No` column.
- **File names** keep Chinese and other scripts. In 1.0.1 different groups could become the same name and were merged into one file.
- **CSV** starts with a UTF-8 BOM so Excel shows Chinese text correctly.
- `Total_3D_Length` is 0 instead of empty at the first node. An input column that clashes with an output or reserved name (such as `fid`) becomes `attr_<name>`.

### Fixed
- Shapefile number columns were written as text.
- An elevation raster could not be left out when the project contained any raster.
- Failed Shapefile writes were reported as finished.

### Added
- Reports in HTML, PDF and Excel, in Chinese or English.
- KP to points, points to KP and DCC, and cutting lines by KP range, each with its own report.
- KP panel: live KP and DCC on the map, click to copy, linked with an elevation profile that zooms, pans and exports PNG or CSV.
- Comparison with earlier elevation rasters: difference columns, table and chart.
- Optional slope, turn angle and bend radius.
- Processing algorithms (`linenodeprocessor:…`) for batch, models and `qgis_process`.
- Start KP, reversed direction, continuous KP through a group with an order field, round KP alignment, `KP 12+345.6` text.
- GeoPackage output, nodes added to the map with KP labels, `Node_Type` and `Line_ID` columns.
- Runs in the background with progress and cancel. Each run from the window gets its own folder.
- QGIS 4 (Qt 6) support; QGIS 3.28 or later still works from the same package.
- Traditional Chinese interface, remembered settings, unit and integration tests.

# Line Node Processor

QGIS plugin for KP (chainage) work along lines: nodes with length and elevation, KP and DCC lookup, cutting by KP range, live KP on the map, elevation profiles and reports.

沿線 KP 工具：產生節點、KP 與點位互查（含 DCC）、依 KP 範圍切線、地圖即時讀 KP、互動縱剖面、多期高程比較，並輸出 HTML、PDF、Excel 報表。介面會依 QGIS 語言顯示中文或英文。

| Tool | 用途 |
|---|---|
| Create KP nodes and reports | 產生 KP 節點、資料檔與報表 |
| KP panel: map and profile | 在地圖上讀 KP 與 DCC，並與縱剖面連動 |
| KP to points | KP 清單或表格轉成點位 |
| Points to KP and DCC | 查點位的 KP 與偏距 |
| Cut lines by KP range | 切出 KP 範圍內的路由 |

## Install
**Plugins → Manage and Install Plugins → Install from ZIP**, then select the plugin ZIP. Works on QGIS 3.28 or later, including QGIS 4. No extra Python packages are needed.

## Use
- **Windows and panel**: *Plugins → Line Node Processor*, or the toolbar button's arrow. Every run of the node window writes to a new folder, so earlier results are not overwritten.
- **Processing Toolbox**: *Line Node Processor*, also in batch, models and `qgis_process`: `linenodeprocessor:createkpnodes`, `:kptopoints`, `:pointstokp`, `:cutbykp`. Here, existing files with the same name are replaced.

The line layer must use a projected coordinate system in metres. The elevation raster is optional and may use another coordinate system.

| Setting | Meaning |
|---|---|
| Interval | Distance between nodes; 0 keeps only the original vertices |
| Group by | One CSV/Shapefile per value; without it, one per line |
| KP runs continuously through each group | Joins the lines of a group in layer order or by the order field. Gaps are reported, not counted |
| Restart KP at every part | Each part of a multipart line gets its own KP from the start KP, and a `Part_No` column. Not available together with continuous KP |
| Start KP / Reverse | KP of the first node, and which end KP starts from |
| Round KP values | With start KP 123.4 and interval 100, nodes fall at 200, 300, … |

KP can be typed or read from a table as a number (m or km) or as text such as `12+345.6` or `KP 12+345.6`. Ranges look like `0+500 - 1+200`.

## Output columns
`Longitude, Latitude, Easting, Northing, Elevation, Distance, Length_3D, Azimuth, KP, Total_3D_Length`, the group column, `KP_Text, Node_Type, Line_ID`, then the original attributes.

- **KP, Distance**: along-line length in the plane of the coordinate system. No map scale factor correction is applied.
- **Length_3D**: uses the elevation difference between consecutive nodes, so it depends on the interval. Where an elevation is missing, the 2D length is used and the report says how much.
- **Azimuth**: grid azimuth from the previous node to this one.
- **Elevation**: value of the raster cell under the node.
- **Slope_Deg** (optional): elevation change over the chosen length on each side of the node; positive rises towards higher KP.
- **Turn_Deg, Bend_R** (optional): change of direction at an original vertex (right positive), and the radius of the circle through the node and the points the chosen length before and after it. The radius depends on that length and on how densely the line was digitised.
- **Elev_…, dZ_…** (optional): value of each earlier raster, and main raster − earlier raster. Negative means the surface is now lower.
- **DCC**: distance across the route, positive to the right when looking towards higher KP. Past a route end it is the straight distance to that end, marked in `Beyond_End`.

## Develop
```
python -m unittest discover -s tests -p test_core.py   # no QGIS needed
python tests/test_qgis.py                              # with QGIS's Python
python scripts/build_zip.py                            # dist/line_node_processor-<version>.zip
```
To release: raise `version` in `metadata.txt` and set `DEV_BUILD = False` in `compat.py`.

License: GPL-3.0-or-later

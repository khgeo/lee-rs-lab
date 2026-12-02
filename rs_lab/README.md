# LEE RS Lab (QGIS plugin)

A remote sensing teaching lab in QGIS — free satellite data with **no account or login**, in English or ខ្មែរ.
Khmer manual (15 lessons): https://khgeo.github.io/lee-rs-lab/

## Install
QGIS → Plugins → Manage and Install Plugins → search **LEE RS Lab** (or *Install from ZIP*).
Optional: 1 Data › Setup → *Install scikit-learn* for Random Forest, SVM and kNN.

## Workflow
| Tab | What you do |
|---|---|
| 1 Data | Study area from admin boundaries (province → district → commune) or your own layer; cloud-masked Sentinel-2, Landsat 5–9, Sentinel-1, MODIS, Copernicus DEM, WorldCover, JRC water — only the pixels inside the area |
| 2 Enhance | Band combinations, stretch, spectral indices, band math, **feature stack**, filters, PCA |
| 3 Classify | K-means / ISODATA, 7 supervised classifiers, magic-wand training, accuracy with area-adjusted estimates, clean-up, A4 map layout |
| 4 Change | From → to matrix, Sankey diagram, image differencing |
| 5 LEE | Earth-Engine-style scripts run on your computer (32 examples) |

**Feature stack** (2 Enhance › Spectral indices): adds indices, texture (GLCM), other dates (indices + ΔNDVI),
Sentinel-1 (VV, VH, RVI) and terrain (elevation, slope) to the image bands, ready for classification.

**Map layout**: rounded scale, coordinate grid, inset map, north arrow, legend and an automatic title
(e.g. ផែនទីការប្រើប្រាស់ដី ក្នុងស្រុក… ខេត្ត… ឆ្នាំ…).

## Data sources
Microsoft Planetary Computer and Earth Search (STAC, Cloud-Optimised GeoTIFF) · HDX COD-AB, Open Development
Cambodia, geoBoundaries and OpenStreetMap (boundaries, Khmer names) · Esri, Google, EOX, OSM, CARTO basemaps.
Note: the HDX / ODC boundaries date from 2018 / 2014; later changes (e.g. Khan Kambol, 2019) are not included —
load your own boundary file if you need them.

Author: YAM Sarath · github.com/khgeo · GPL-2.0

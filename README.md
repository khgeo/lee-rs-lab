# LEE RS Lab: ការយកព័ត៌មានពីចម្ងាយក្នុង QGIS ដោយមិនចាំបាច់មានគណនី

**A remote sensing teaching lab inside QGIS, with no account and no login. English and ខ្មែរ.**

[![Manual](https://img.shields.io/badge/manual-khgeo.github.io%2Flee--rs--lab-0f8a96)](https://khgeo.github.io/lee-rs-lab/)
[![QGIS plugin](https://img.shields.io/badge/QGIS_plugin-LEE_RS_Lab-589632)](https://plugins.qgis.org/plugins/author/YAM%20Sarath/)
[![Download](https://img.shields.io/github/v/release/khgeo/lee-rs-lab?label=release)](https://github.com/khgeo/lee-rs-lab/releases/latest)
[![Plugin: GPL-2.0+](https://img.shields.io/badge/plugin-GPL--2.0%2B-blue)](LICENSE)
[![Manual: CC BY-SA 4.0](https://img.shields.io/badge/manual-CC%20BY--SA%204.0-lightgrey)](https://creativecommons.org/licenses/by-sa/4.0/)

LEE RS Lab is an open-source QGIS plugin that teaches the complete remote sensing workflow in one guided panel, from choosing a study area to a validated land cover map and a change analysis. Students need no account, API key or cloud project. They pick a province, district or commune from built-in Cambodian boundaries, and the plugin downloads cloud-masked Sentinel-2, Landsat, Sentinel-1, MODIS, elevation and land cover data from Microsoft Planetary Computer and Earth Search. Only the pixels inside the study area are read, and every step runs on the student's own computer with NumPy and GDAL.

![LEE RS Lab in QGIS with the Khmer interface](paper/figure1.jpg)

*LEE RS Lab with the Khmer interface: a Random Forest land cover map of Kampong Tralach district from a Landsat 9 composite (2026), with the class legend (left) and the supervised classification section with the area table (right).*

## What the panel covers

The five tabs follow the order of a typical course:

1. **Data:** study area, scene search, cloud-masked composites, DEM and other datasets.
2. **Enhancement:** band combinations and stretch, spectral indices, filters and principal components.
3. **Classification:** K-means and ISODATA clustering, a multi-season Sentinel-2 and Sentinel-1 feature stack with a cluster-labelling table, and supervised classification by Maximum Likelihood, Minimum Distance, Spectral Angle Mapper, Parallelepiped, Random Forest, SVM and k-nearest neighbours. Then accuracy assessment with Cochran sample sizes and area-adjusted estimates with 95% confidence intervals (Olofsson et al., 2014).
4. **Change:** from-to change detection with a Sankey diagram.
5. **LEE (Local Earth Engine):** Earth Engine style scripts, such as `lee.ImageCollection(...).filterDate(...).median()`, run locally, with 32 ready examples. Students see the code behind the buttons and are prepared for Google Earth Engine.

The whole interface switches between English and Khmer, and every section has a short built-in lesson. A **Basic / Advanced** switch hides advanced tools from beginners, and a click-to-grow **magic wand** turns one click into a training polygon of similar, connected pixels. Each student's results can be exported as an A4 map layout and a PDF lab report.

## Why it was made

The author has taught the third-year basic remote sensing course at the Royal University of Phnom Penh for about five years, with around 250 students each year, using the Semi-Automatic Classification Plugin (SCP). In that setting the practical work is slow: an unsupervised classification exercise takes about three hours and a supervised one about six. Most of that time goes on creating EarthExplorer accounts, downloading full scenes of several hundred megabytes over a shared network, and finding and clipping boundary layers, not on remote sensing concepts. The interface and materials are also in English, while many students learn best in Khmer.

| Step | Current course workflow (SCP) | LEE RS Lab |
| --- | --- | --- |
| Account | USGS EarthExplorer account for every student | None |
| Imagery | Download complete scenes (hundreds of MB each) | Only the pixels of the study area, as a cloud-masked composite |
| Study area | Find and load a boundary layer, clip each scene | Choose province, district or commune from built-in Cambodian boundaries (Khmer names) |
| Language | English interface and documents | English or Khmer interface, 15 Khmer lessons |
| Training data | Draw polygons by hand | Draw by hand, magic wand (one click), or automatic points from ESA WorldCover |
| Accuracy and area | Confusion matrix | Cochran sample size, labelling tool, confusion matrix, area-adjusted areas with 95% confidence intervals |

For the 465 km² example district, the six-band Landsat composite is about ten megabytes, instead of several full scenes.

The plugin also teaches good practice that introductory courses often skip. It separates training accuracy from independent accuracy, reports user's and producer's accuracy, and replaces pixel-counting areas with the stratified estimator of Olofsson et al. (2014). The manual reports the real, imperfect results of its example (overall accuracy 48%, kappa 0.22) and uses them to discuss why 100% training accuracy, or a large apparent change between two dates, can be misleading.

## Manual (Khmer, 15 lessons)

Read online: **https://khgeo.github.io/lee-rs-lab/**

PDF: [lee-rs-lab-manual-km.pdf](docs/downloads/lee-rs-lab-manual-km.pdf)

<img src="docs/assets/img/cover.jpg" alt="LEE RS Lab manual cover" width="320" align="right">

| Lessons | Topics |
| --- | --- |
| 1 to 4 | Area of interest, scene search, composite and download, DEM and other datasets |
| 5 to 7 | Band combinations and stretch, NDVI and MNDWI, filters and PCA |
| 8 to 11 | K-means, training data (magic wand or drawing), Random Forest and six other classifiers, accuracy |
| 12 to 13 | Clean-up, polygons and map layout, from-to change 2020 to 2026 with Sankey |
| 14 to 15 | LEE scripts (land surface temperature, Sentinel-1 rice calendar), PDF report |

Lessons 1 to 13 use one real example, Kampong Tralach district in Kampong Chhnang province (464.6 km², on the Tonle Sap river), with Landsat 9 (2026) and Landsat 8 (2020) screenshots of the Khmer interface. Lessons 14 and 15 use the earlier Moha Khnhoung commune example.

To localise the plugin to another language, translate one JSON file (`rs_lab/i18n/km.json`) and the manual.

## Install the plugin

1. In QGIS 3.22 to 3.44, open **Plugins > Manage and Install Plugins**.
2. In the **All** tab, search for **LEE RS Lab** and click **Install Plugin**. QGIS then offers updates automatically.
3. Click the LEE RS Lab icon on its toolbar.
4. Optional: *1 Data > Setup > Install scikit-learn* for Random Forest, SVM and kNN.

Offline classroom? Download **lee_rs_lab.zip** from [Releases](https://github.com/khgeo/lee-rs-lab/releases/latest) and use **Install from ZIP** instead.

The **Help** button in the plugin opens a short offline guide with a link to the manual.

## Tests

```bash
python -m pytest -q tests
```

The automated tests cover the numerical core without QGIS and run on GitHub Actions for every change. Among other things, they check that the area-adjusted estimator reproduces the worked example of Olofsson et al. (2014), that clustering and classifiers recover known classes, that the magic wand follows field boundaries, and that every interface string has a Khmer translation. GDAL tests are skipped when GDAL is not installed.

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to report problems, ask for help (English or Khmer) and propose changes.

## Repository

```
rs_lab/                    QGIS plugin (the folder QGIS installs)
docs/                      Manual (MkDocs Material), published on GitHub Pages
  index.md, lessons/       15 lessons
  assets/img/              annotated screenshots and charts
  downloads/               PDF of the manual
tests/                     pytest suite (no QGIS needed)
paper/                     JOSE paper draft (paper.md, paper.bib)
mkdocs.yml
.github/workflows/
  deploy.yml               builds the manual on every push to main
  release.yml              push to main: release v<version> with lee_rs_lab.zip and the PDF
  tests.yml                runs the tests on every change to rs_lab/ or tests/
  draft-pdf.yml            builds the paper PDF (Open Journals draft action)
```

To release a new version, raise `version=` in `rs_lab/metadata.txt` and push to `main`. The workflow creates release v<version> with the zip and the PDF.

## Rebuild the PDF manual

```bash
pip install -r requirements.txt playwright pypdf pyyaml && playwright install chromium
python tools/build_pdf.py        # writes docs/downloads/lee-rs-lab-manual-km.pdf (cover from tools/cover.pdf)
```

## Paper

A paper describing LEE RS Lab is being prepared for the Journal of Open Source Education (JOSE). The draft is in [paper/](paper/).

## Author and licences

YAM Sarath (យាំ សារដ្ឋ), Department of Geography, Royal University of Phnom Penh. Part of the [khgeo](https://khgeo.github.io/) book series.

Plugin code: GPL-2.0-or-later. Manual text and figures: CC BY-SA 4.0. Khmer fonts (Battambang, Siemreap, Moul) by Danh Hong, SIL Open Font License.

Imagery: Copernicus programme of the European Union and ESA, and USGS/NASA (Landsat), through Microsoft Planetary Computer and Earth Search. Administrative boundaries for Cambodia: Open Development Cambodia.

# dgt-dtm-tiles

Converts DTM (Digital Terrain Model) COG files from [DGT](https://www.dgterritorio.gov.pt/) into a [PMTiles](https://protomaps.com/pmtiles) archive suitable for use as a MapLibre `raster-dem` terrain source.

DGT provides DTM data derived from LiDAR surveys at 50 cm resolution in Cloud-Optimized GeoTIFF (COG) format. This tool handles merging multiple tiles, reprojecting, RGB-encoding elevation values, and packaging the result as a single PMTiles file that can be hosted on any static file host.

## Requirements

- Python 3.9+
- GDAL (the `gdalbuildvrt` CLI tool)

## Installation

```bash
pipx install git+https://github.com/olafveerman/dgt-dtm-tiles
```

For development:
```bash
git clone https://github.com/olafveerman/dgt-dtm-tiles
cd dgt-dtm-tiles
pipx install -e .
```

## Usage

```bash
dgt-dtm-tiles *.tif -o terrain.pmtiles
```

With explicit zoom range:
```bash
dgt-dtm-tiles tile1.tif tile2.tif tile3.tif -o terrain.pmtiles --min-zoom 10 --max-zoom 16
```

```
Usage: dgt-dtm-tiles [OPTIONS] INPUTS...

  Convert DGT DTM COG files to PMTiles.

Options:
  -o, --output TEXT       Output PMTiles file.  [default: terrain.pmtiles]
  --min-zoom INTEGER      Minimum zoom level.   [default: 10]
  --max-zoom INTEGER      Maximum zoom level.   [default: 16]
  --help                  Show this message and exit.
```

**On zoom levels:** DGT's 50 cm DTM contains enough detail for zoom 17, but MapLibre interpolates elevation between tile pixels — zoom 16 is sufficient for most use cases and keeps the output file size manageable. Zoom 10–16 covers the full range from regional context to sub-metre terrain detail.

## Getting DGT DTM data

1. Go to the [Centro de Dados](https://cdd.dgterritorio.gov.pt) of DGT
2. Search for **MDT** (Modelo Digital do Terreno)
3. Select the tiles covering your area of interest and download the COG files

DGT data is in EPSG:3763 (PT-TM06 / ETRS89). This tool reprojects automatically.

## Hosting on GitHub

Upload the output file to a GitHub release:

```bash
gh release create v1 terrain.pmtiles --title "Terrain tiles"
```

PMTiles requires HTTP range request support. GitHub Releases, GitHub Pages, Cloudflare R2, and AWS S3 all support this.

## Using in MapLibre GL JS

Install the PMTiles protocol handler:

```bash
npm install pmtiles
```

Register the protocol and add the terrain source:

```js
import maplibregl from 'maplibre-gl';
import { Protocol } from 'pmtiles';

// Register the pmtiles:// protocol
const protocol = new Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile.bind(protocol));

const map = new maplibregl.Map({
  container: 'map',
  style: {
    version: 8,
    sources: {
      'dgt-terrain': {
        type: 'raster-dem',
        url: 'pmtiles://https://your-username.github.io/your-repo/terrain.pmtiles',
        encoding: 'mapbox',
        tileSize: 512,
      },
      // ... your other sources
    },
    layers: [
      // ... your layers
    ],
  },
});

map.on('load', () => {
  map.setTerrain({ source: 'dgt-terrain', exaggeration: 1.5 });

  // Optional: sky layer for atmosphere effect
  map.addLayer({
    id: 'sky',
    type: 'sky',
    paint: {
      'sky-type': 'atmosphere',
      'sky-atmosphere-sun': [0.0, 90.0],
      'sky-atmosphere-sun-intensity': 15,
    },
  });
});
```

Enable pitch and bearing controls so the user can tilt the map:

```js
map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }));
```

## How it works

1. **Merge** — multiple COG files are combined into a GDAL VRT
2. **Reproject** — warped to EPSG:4326 using bilinear resampling on raw elevation values (reprojection must happen before encoding, since bilinear resampling on packed RGB integers would produce incorrect elevations)
3. **Encode** — elevation values are packed into RGB channels using the [Mapbox terrain-RGB](https://docs.mapbox.com/data/tilesets/reference/mapbox-terrain-dem-v1/) format: `elevation = -10000 + (R×65536 + G×256 + B) × 0.1`
4. **Tile** — tiled to MBTiles using nearest-neighbour resampling (to avoid corrupting the packed values)
5. **Package** — MBTiles converted to a single PMTiles archive

## License

MIT

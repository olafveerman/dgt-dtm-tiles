#!/usr/bin/env python3
"""Convert DGT elevation COG files to PMTiles for use as a MapLibre raster-dem source."""

import os
import shutil
import subprocess
import sys

import numpy as np
import rasterio
import tempfile
from pathlib import Path

import click


def _venv_bin(name: str) -> str:
    """Return the path to a CLI tool in the same Python environment as this script.

    pipx installs rasterio (and its 'rio' entry point) into an isolated virtualenv.
    Calling bare 'rio' via subprocess resolves against the system PATH, which won't
    find it. Using the bin directory of sys.executable ensures we get the right one.
    """
    candidate = os.path.join(os.path.dirname(sys.executable), name)
    return candidate if os.path.isfile(candidate) else name


def check_dependencies():
    missing = [t for t in ("gdalbuildvrt",) if not shutil.which(t)]
    if not os.path.isfile(_venv_bin("rio")) and not shutil.which("rio"):
        missing.append("rio")
    if missing:
        raise click.ClickException(
            f"Missing required tools: {', '.join(missing)}. "
            "Install GDAL and rasterio before running this script."
        )


def reproject_to_4326(src_path: str, dst_path: str):
    from rasterio.warp import calculate_default_transform, reproject, Resampling

    with rasterio.open(src_path) as src:
        # Read as a plain numpy array so the source's nodata metadata (often 0
        # for DGT COGs) is completely detached. Passing src_nodata=None to
        # reproject() only skips masking when the source is an array — when it's
        # a rasterio.Band the dataset nodata is still applied.
        data = src.read(1)
        src_transform = src.transform
        src_crs = src.crs
        transform, width, height = calculate_default_transform(
            src_crs, "EPSG:4326", src.width, src.height, *src.bounds
        )

    dst_profile = {
        "driver": "GTiff",
        "dtype": str(data.dtype),
        "width": width,
        "height": height,
        "count": 1,
        "crs": "EPSG:4326",
        "transform": transform,
        "nodata": -9999,
        "compress": "deflate",
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
    }

    with rasterio.open(dst_path, "w", **dst_profile) as dst:
        reproject(
            source=data,
            destination=rasterio.band(dst, 1),
            src_transform=src_transform,
            src_crs=src_crs,
            dst_transform=transform,
            dst_crs="EPSG:4326",
            resampling=Resampling.bilinear,
            src_nodata=None,
            dst_nodata=-9999,
        )


def encode_rgb(src_path: str, dst_path: str):
    """Encode elevation GeoTIFF as Mapbox terrain-RGB.

    Builds a clean output profile rather than inheriting the COG input profile,
    which can carry BLOCKXSIZE without TILED=YES and cause GDAL warnings.
    """
    with rasterio.open(src_path) as src:
        data = src.read(1).astype(np.float64)
        nodata = src.nodata
        profile = {
            "driver": "GTiff",
            "dtype": "uint8",
            "count": 3,
            "width": src.width,
            "height": src.height,
            "crs": src.crs,
            "transform": src.transform,
            "tiled": True,
            "blockxsize": 256,
            "blockysize": 256,
            "compress": "deflate",
        }

    # Mapbox terrain-RGB: elevation = -10000 + (R×65536 + G×256 + B) × 0.1
    packed = ((data + 10000) / 0.1).clip(0, 16_777_215).astype(np.uint32)
    rgb = np.stack([
        (packed >> 16) & 0xFF,
        (packed >> 8) & 0xFF,
        packed & 0xFF,
    ]).astype(np.uint8)

    # Set NoData pixels to R=G=B=0 (encodes as -10000m) so edge fill areas
    # don't produce visible artefacts in the terrain.
    if nodata is not None:
        mask = data == nodata
        rgb[:, mask] = 0

    with rasterio.open(dst_path, "w", **profile) as dst:
        dst.write(rgb)


def write_pmtiles(mbtiles_path: str, output_path: str, min_zoom: int, max_zoom: int):
    import sqlite3
    from pmtiles.convert import mbtiles_to_pmtiles

    # rio-mbtiles omits minzoom/maxzoom from the metadata table; patch them in
    # so mbtiles_to_pmtiles can build a valid PMTiles header.
    conn = sqlite3.connect(mbtiles_path)
    existing = {row[0] for row in conn.execute("SELECT name FROM metadata")}
    for name, value in [("minzoom", min_zoom), ("maxzoom", max_zoom)]:
        if name not in existing:
            conn.execute("INSERT INTO metadata VALUES (?, ?)", (name, str(value)))
    conn.commit()
    conn.close()

    mbtiles_to_pmtiles(mbtiles_path, output_path, max_zoom)


@click.command()
@click.argument("inputs", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("-o", "--output", default="terrain.pmtiles", show_default=True,
              help="Output PMTiles file.")
@click.option("--min-zoom", default=10, show_default=True,
              help="Minimum zoom level.")
@click.option("--max-zoom", default=16, show_default=True,
              help="Maximum zoom level.")
def main(inputs, output, min_zoom, max_zoom):
    """Convert DGT elevation COG files (DTM, DSM, or DEM) to PMTiles.

    Accepts one or more GeoTIFF/COG files containing elevation data.
    Multiple files are merged before processing.

    \b
    Example:
        dgt-dtm-tiles *.tif -o terrain.pmtiles --max-zoom 16
    """
    check_dependencies()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # Merge multiple inputs into a single VRT
        if len(inputs) > 1:
            click.echo(f"Merging {len(inputs)} COG files...")
            vrt = str(tmp / "merged.vrt")
            subprocess.run(["gdalbuildvrt", vrt, *inputs], check=True)
            source = vrt
        else:
            source = str(inputs[0])

        click.echo("Reprojecting to EPSG:4326...")
        warped = str(tmp / "warped.tif")
        reproject_to_4326(source, warped)

        click.echo("Encoding elevation as RGB (Mapbox format)...")
        rgb = str(tmp / "rgb.tif")
        encode_rgb(warped, rgb)

        # Tile to MBTiles. Use nearest resampling since the data is now RGB-encoded
        # integers — averaging packed values would corrupt elevation readings.
        click.echo(f"Tiling zoom levels {min_zoom}–{max_zoom}...")
        mbtiles = str(tmp / "terrain.mbtiles")
        subprocess.run([
            _venv_bin("rio"), "mbtiles",
            "--zoom-levels", f"{min_zoom}..{max_zoom}",
            "--format", "PNG",
            "--resampling", "nearest",
            rgb, mbtiles,
        ], check=True)

        click.echo("Writing PMTiles...")
        write_pmtiles(mbtiles, output, min_zoom, max_zoom)

    click.echo(f"Done → {output}")


if __name__ == "__main__":
    main()

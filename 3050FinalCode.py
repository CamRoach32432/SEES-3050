# ============================================================
# Cell 1: imports and CONFIG (ALL settings live here)
# ============================================================
import os
import re
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import arcpy
from arcpy.sa import Con, ExtractByMask, Aggregate

arcpy.CheckOutExtension("Spatial")      # Spatial Analyst license
arcpy.env.overwriteOutput = True

# Project folder on the S: drive. ArcGIS Pro starts notebooks in C:\WINDOWS\system32,
# so os.getcwd() cannot be used here. The outputs folder is created inside this folder.
BASE = r"S:\2026_Fall\SEES-3050\STUDENT\hwbauer\3050FINALPROJECT\project\3050final"

CONFIG = {
    # ---- INPUTS (raw data is only read, never written) ----
    "dem_folder": r"S:\2026_Fall\SEES-3050\STUDENT\hwbauer\3050FINALPROJECT\project\3050final\DEMs",   # folder with the USGS .tif tiles
    "dem_z_to_m": 1.0,       # 1.0 if DEM heights are meters, 0.3048 if feet (check the metadata!)

    # ---- SEA LEVEL SETTINGS ----
    # Present-day MHHW at the Mayport gauge in NAVD88 (meters), from NOAA Tides & Currents.
    # NOAA bench mark sheet, station 8720218 (published 12/15/2020, epoch 1983-2001):
    # MHHW = 1.511 m and NAVD88 = 0.911 m, both above MLLW, so MHHW in NAVD88 = 1.511 - 0.911 = 0.600 m
    "mhhw_navd88_m": 0.600,
    # Sea level rise in meters relative to the 1992 base year (verify against NOAA's scenario tool)
    "scenarios": {
        "IntLow_2050": 0.34,
        "IntHigh_2050": 0.44,
        "IntLow_2100": 0.68,
        "IntHigh_2100": 1.59,
    },
    # Pairs of scenarios to compare for Question 2: (from, to)
    "comparisons": [
        ("IntLow_2050", "IntLow_2100"),
        ("IntHigh_2050", "IntHigh_2100"),
        ("IntLow_2100", "IntHigh_2100"),
    ],

    # ---- OUTPUTS ----
    "out_folder": os.path.join(BASE, "outputs"),
    "gdb_name": "results.gdb",

    # ---- RUN OPTIONS ----
    "max_tiles": None,        # use 2 for a quick test run, None for all tiles
    "plot_aggregate": 20,     # coarsen by this factor for maps/histogram only (full 1 m is too big to plot)
    "test_window_m": 2000,    # size of the small square used for the hand-check test
}
print("Project folder:", BASE)

# ============================================================
# Cell 2: functions that find and check the inputs
# ============================================================
def find_tiles(folder, max_tiles=None):
    """Return one .tif per tile ID, skipping duplicate downloads like '(1)' or ' 1.tif'."""
    if not os.path.isdir(folder):
        raise FileNotFoundError(f"DEM folder not found: {folder}")
    by_id = {}
    for name in os.listdir(folder):
        if not name.lower().endswith(".tif"):
            continue
        # Tile IDs look like x43y336 in the USGS file names
        match = re.search(r"x(\d+)y(\d+)", name)
        if match is None:
            print(f"Skipping (no tile ID in name): {name}")
            continue
        by_id.setdefault(match.groups(), []).append(name)

    tiles = []
    for tile_id, names in sorted(by_id.items()):
        names.sort(key=len)                      # the shortest name is the original download
        tiles.append(os.path.join(folder, names[0]))
        for dup in names[1:]:
            print(f"Duplicate skipped: {dup}")
    if not tiles:
        raise ValueError(f"No .tif tiles found in {folder}")
    if max_tiles:
        tiles = tiles[:max_tiles]
    print(f"Using {len(tiles)} unique tiles")
    return tiles


def check_tiles(tiles):
    """Make sure all tiles share one projected (meter) coordinate system and cell size."""
    systems, cell_sizes = set(), set()
    for tile in tiles:
        sr = arcpy.Describe(tile).spatialReference
        ras = arcpy.Raster(tile)
        systems.add(sr.name)
        cell_sizes.add((round(ras.meanCellWidth, 4), round(ras.meanCellHeight, 4)))
        if sr.linearUnitName != "Meter":
            raise ValueError(f"{os.path.basename(tile)} is not in meters ({sr.linearUnitName}).")
        if ras.noDataValue is None:
            print(f"WARNING: no NoData value defined for {os.path.basename(tile)}")
    if len(systems) > 1:
        raise ValueError(f"Tiles use different coordinate systems: {systems}")
    if len(cell_sizes) > 1:
        raise ValueError(f"Tiles have different cell sizes: {cell_sizes}")
    print("Coordinate system:", list(systems)[0], "| cell size (m):", list(cell_sizes)[0])
    return arcpy.Describe(tiles[0]).spatialReference


def check_config(cfg):
    """Stop early, with a clear message, if a setting is missing or wrong."""
    if not os.path.isdir(cfg["dem_folder"]):
        raise FileNotFoundError(f"dem_folder not found: {cfg['dem_folder']}")
    if cfg["mhhw_navd88_m"] is None:
        raise ValueError("Set CONFIG['mhhw_navd88_m'] (MHHW at Mayport in NAVD88, meters) before running.")
    if not cfg["scenarios"]:
        raise ValueError("CONFIG['scenarios'] is empty.")
    for name, rise in cfg["scenarios"].items():
        if rise < 0:
            raise ValueError(f"Scenario {name} has a negative rise: {rise}")
    for a, b in cfg["comparisons"]:
        if a not in cfg["scenarios"] or b not in cfg["scenarios"]:
            raise ValueError(f"Comparison ({a}, {b}) uses a scenario that is not in CONFIG['scenarios'].")
    print("Config checks passed.")

# ============================================================
# Cell 3: functions that prepare the data
# ============================================================
def make_gdb(folder, name):
    """Create the output file geodatabase if it does not exist."""
    os.makedirs(folder, exist_ok=True)
    gdb = os.path.join(folder, name)
    if not arcpy.Exists(gdb):
        arcpy.management.CreateFileGDB(folder, name)
    return gdb


def make_mosaic(tiles, gdb, name, sr):
    """Combine all DEM tiles into one raster (float32 to keep decimals). This is the study area."""
    out = os.path.join(gdb, name)
    arcpy.management.MosaicToNewRaster(
        input_rasters=tiles, output_location=gdb, raster_dataset_name_with_extension=name,
        coordinate_system_for_the_raster=sr, pixel_type="32_BIT_FLOAT",
        number_of_bands=1, mosaic_method="FIRST")
    print("Mosaic created:", out)
    return out


def dem_summary(dem_path):
    """Basic statistics of the study-area DEM (computed by ArcGIS on the full 1 m raster)."""
    arcpy.management.CalculateStatistics(dem_path)

    def prop(name):
        return float(arcpy.management.GetRasterProperties(dem_path, name).getOutput(0))

    ras = arcpy.Raster(dem_path)
    summary = {
        "min_m": prop("MINIMUM") * CONFIG["dem_z_to_m"],
        "max_m": prop("MAXIMUM") * CONFIG["dem_z_to_m"],
        "mean_m": prop("MEAN") * CONFIG["dem_z_to_m"],
        "std_m": prop("STD") * CONFIG["dem_z_to_m"],
        "columns": int(prop("COLUMNCOUNT")),
        "rows": int(prop("ROWCOUNT")),
        "cell_size_m": ras.meanCellWidth,
    }
    summary["total_cells"] = summary["columns"] * summary["rows"]
    return summary

# ============================================================
# Cell 4: functions that measure exposure
# ============================================================
def exposure_counts(dem_ras, threshold, gdb, tag):
    """Count exposed and valid cells. Returns (saved raster path, exposed cells, valid cells)."""
    # 1 = at or below the threshold, 0 = above it, NoData stays NoData
    flag = Con(dem_ras <= threshold, 1, 0)
    path = os.path.join(gdb, f"exposed_{tag}")
    flag.save(path)

    # An integer raster has an attribute table with a Value and a Count for each value
    arcpy.management.BuildRasterAttributeTable(path, "Overwrite")
    counts = {0: 0, 1: 0}
    with arcpy.da.SearchCursor(path, ["Value", "Count"]) as cursor:
        for value, count in cursor:
            counts[int(value)] = int(count)
    return path, counts[1], counts[0] + counts[1]


def run_scenarios(cfg, dem_path, gdb):
    """Loop over the scenarios and return a results table plus the saved exposure rasters."""
    dem_ras = arcpy.Raster(dem_path)
    cell_km2 = dem_ras.meanCellWidth * dem_ras.meanCellHeight / 1e6

    # "Present_MHHW" (no rise) is added as a baseline for comparison
    levels = {"Present_MHHW": 0.0}
    levels.update(cfg["scenarios"])

    rows, rasters = [], {}
    for name, rise in levels.items():
        threshold_m = cfg["mhhw_navd88_m"] + rise
        threshold = threshold_m / cfg["dem_z_to_m"]          # back to DEM units
        path, exposed, valid = exposure_counts(dem_ras, threshold, gdb, name)
        rasters[name] = path
        rows.append({
            "scenario": name,
            "rise_m": rise,
            "threshold_navd88_m": round(threshold_m, 3),
            "exposed_km2": exposed * cell_km2,
            "valid_land_km2": valid * cell_km2,
            "pct_exposed": 100.0 * exposed / valid if valid else np.nan,
        })
        print(f"{name}: threshold {threshold_m:.2f} m -> {exposed * cell_km2:,.1f} km2 exposed")

    table = pd.DataFrame(rows)
    print(f"Study area (valid DEM cells): {table['valid_land_km2'].iloc[0]:,.1f} km2")
    return table, rasters


def change_table(table, comparisons):
    """Question 2: how much does exposure grow between scenarios?"""
    lookup = table.set_index("scenario")
    rows = []
    for a, b in comparisons:
        rows.append({
            "from": a, "to": b,
            "change_km2": lookup.loc[b, "exposed_km2"] - lookup.loc[a, "exposed_km2"],
            "change_pct_points": lookup.loc[b, "pct_exposed"] - lookup.loc[a, "pct_exposed"],
        })
    return pd.DataFrame(rows)

# ============================================================
# Cell 5: figures and a hand-check test
# ============================================================
def to_array(raster, factor):
    """Coarsen a raster by `factor` and return it as a NumPy array plus its map extent."""
    agg = Aggregate(raster, factor, "MEAN", "EXPAND", "DATA")
    arr = arcpy.RasterToNumPyArray(agg, nodata_to_value=np.nan)
    ext = agg.extent
    return arr, [ext.XMin, ext.XMax, ext.YMin, ext.YMax]


def plot_elevation(dem_path, factor, out_folder, z_to_m):
    """Elevation map and histogram. Returns approximate median elevation (from the coarse copy)."""
    arr, extent = to_array(dem_path, factor)
    arr = arr * z_to_m
    values = arr[~np.isnan(arr)]

    fig, ax = plt.subplots(figsize=(7, 7))
    im = ax.imshow(arr, extent=extent, cmap="terrain",
                   vmin=np.percentile(values, 1), vmax=np.percentile(values, 99))
    fig.colorbar(im, ax=ax, label="Elevation (m, NAVD88)", shrink=0.7)
    ax.set_title("Study area elevation (DEM coverage)")
    ax.set_xlabel("Easting (m, UTM 17N)")
    ax.set_ylabel("Northing (m)")
    fig.savefig(os.path.join(out_folder, "fig_elevation_map.png"), dpi=200, bbox_inches="tight")
    plt.show()

    fig, ax = plt.subplots(figsize=(7, 4))
    ax.hist(values, bins=100, range=(np.percentile(values, 0.5), np.percentile(values, 99.5)))
    ax.set_xlabel("Elevation (m, NAVD88)")
    ax.set_ylabel(f"Number of {factor} m cells")
    ax.set_title("Elevation distribution")
    fig.savefig(os.path.join(out_folder, "fig_elevation_hist.png"), dpi=200, bbox_inches="tight")
    plt.show()
    return float(np.median(values))


def plot_exposure(rasters, factor, out_folder):
    """One map per scenario showing the fraction of each coarse cell that is exposed."""
    names = list(rasters.keys())
    ncols = 3
    nrows = int(np.ceil(len(names) / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(5 * ncols, 5 * nrows), squeeze=False)
    for ax, name in zip(axes.flat, names):
        arr, extent = to_array(rasters[name], factor)
        im = ax.imshow(arr, extent=extent, cmap="Blues", vmin=0, vmax=1)
        ax.set_title(name)
        ax.set_xticks([])
        ax.set_yticks([])
    for ax in list(axes.flat)[len(names):]:
        ax.axis("off")                                  # hide unused panels
    fig.colorbar(im, ax=axes, label="Fraction of cell at or below the water level", shrink=0.6)
    fig.savefig(os.path.join(out_folder, "fig_exposure_maps.png"), dpi=200, bbox_inches="tight")
    plt.show()


def test_small_window(dem_path, threshold, gdb, size_m):
    """Compare ArcGIS cell counts with a plain NumPy count on a small square at the center of the DEM."""
    ext = arcpy.Raster(dem_path).extent
    cx, cy = (ext.XMin + ext.XMax) / 2.0, (ext.YMin + ext.YMax) / 2.0
    half = size_m / 2.0
    rectangle = f"{cx - half} {cy - half} {cx + half} {cy + half}"
    window = os.path.join(gdb, "test_window")
    arcpy.management.Clip(dem_path, rectangle, window)

    # Method 1: the same function used for the full analysis
    _, arc_exposed, arc_valid = exposure_counts(arcpy.Raster(window), threshold, gdb, "test")

    # Method 2: plain NumPy, independent of the Spatial Analyst code
    arr = arcpy.RasterToNumPyArray(window, nodata_to_value=np.nan).astype("float64")
    valid = ~np.isnan(arr)
    np_exposed = int(np.sum(arr[valid] <= threshold))
    np_valid = int(valid.sum())

    result = {
        "window_m": size_m, "threshold": round(threshold, 3),
        "arcgis_exposed": arc_exposed, "numpy_exposed": np_exposed,
        "arcgis_valid": arc_valid, "numpy_valid": np_valid,
        "match": (arc_exposed == np_exposed) and (arc_valid == np_valid),
    }
    if np_valid == 0:
        print("WARNING: the test window has no valid cells (the DEM center falls in a gap).")
    print("TEST RESULT:", result)
    return result

# ============================================================
# Cell 6: run everything (this cell only calls the functions above)
# ============================================================
cfg = CONFIG
check_config(cfg)
gdb = make_gdb(cfg["out_folder"], cfg["gdb_name"])

# 1. Inputs
tiles = find_tiles(cfg["dem_folder"], cfg["max_tiles"])
sr = check_tiles(tiles)

# 2. Prepare
dem_study = make_mosaic(tiles, gdb, "dem_mosaic", sr)    # study area = DEM coverage

# 3. Describe the data (Data section of the report)
summary = dem_summary(dem_study)
print(summary)

# 4. Exposure for each scenario (Questions 1-3)
results, rasters = run_scenarios(cfg, dem_study, gdb)
changes = change_table(results, cfg["comparisons"])
print(results.round(2).to_string(index=False))
print(changes.round(2).to_string(index=False))

# 5. Figures
summary["approx_median_m"] = plot_elevation(dem_study, cfg["plot_aggregate"], cfg["out_folder"], cfg["dem_z_to_m"])
plot_exposure(rasters, cfg["plot_aggregate"], cfg["out_folder"])

# 6. Test on a small window, using the highest scenario threshold
top = max(cfg["scenarios"].values()) + cfg["mhhw_navd88_m"]
test = test_small_window(dem_study, top / cfg["dem_z_to_m"], gdb, cfg["test_window_m"])

# 7. Save tables for the report
results.to_csv(os.path.join(cfg["out_folder"], "exposure_results.csv"), index=False)
changes.to_csv(os.path.join(cfg["out_folder"], "exposure_changes.csv"), index=False)
pd.DataFrame([summary]).to_csv(os.path.join(cfg["out_folder"], "dem_summary.csv"), index=False)
pd.DataFrame([test]).to_csv(os.path.join(cfg["out_folder"], "test_result.csv"), index=False)
print("Done. Outputs saved in:", cfg["out_folder"])



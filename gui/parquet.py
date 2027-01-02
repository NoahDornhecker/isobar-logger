"""
Recordings as Parquet files: about 6x smaller than CSV, and pandas, Polars, DuckDB or MATLAB read them in a fraction
of the time. Needs the package pyarrow; everything else works without it.

The columns have the names of the CSV files, the values are the same to the last digit, and the '#' lines are kept
in the file's metadata under "isobar_header":

    pandas.read_parquet("2027-01-02_120000_BMP581.parquet")

The released viewer 1.0.0 and the Android app cannot open them. `python parquet.py <files>` converts Parquet files
back to CSV and CSV files to Parquet; the originals stay.
"""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import os
import sys
from typing import Any, BinaryIO

import numpy as np

COLUMNS = ("t_s", "p_Pa", "T_degC", "RH_pct", "dt_ms", "seq")
FORMAT = ["%.6f", "%.6f", "%.6f", "%.4f", "%.3f", "%d"]  # as in recording.py
HEADER = b"isobar_header"
BLOCK = 1 << 24  # bytes of CSV at a time: a day at full rate has 2.4 GB


def available() -> bool:
    return importlib.util.find_spec("pyarrow") is not None


def _write(src: BinaryIO, out: BinaryIO, header: list[bytes]) -> None:
    import pyarrow as pa
    import pyarrow.csv
    import pyarrow.parquet

    types = {k: pa.int64() if k == "seq" else pa.float64() for k in COLUMNS}
    schema = pa.schema(list(types.items()), metadata={HEADER: b"".join(header)})
    with pa.parquet.ParquetWriter(
        out, schema, compression="zstd", use_dictionary=["p_Pa", "T_degC", "RH_pct", "dt_ms"],  # steps of the sensor
        column_encoding={"t_s": "BYTE_STREAM_SPLIT", "seq": "DELTA_BINARY_PACKED"},
    ) as writer:
        if not src.peek(1):  # header only
            return
        with pa.csv.open_csv(
            src, read_options=pa.csv.ReadOptions(column_names=COLUMNS, block_size=BLOCK),
            convert_options=pa.csv.ConvertOptions(column_types=types, null_values=[], strings_can_be_null=False),
        ) as reader:
            for batch in reader:
                writer.write_table(pa.Table.from_batches([batch]).replace_schema_metadata(schema.metadata))


def convert(path: str, keep: bool = False) -> str:
    """x.csv (or .csv.gz) -> x.parquet. The original is removed once the copy is complete, readable and on the disk."""
    from recording import _fsync, strip_ext

    import pyarrow.parquet

    target = strip_ext(path) + ".parquet"
    tmp = target + ".part"
    try:
        with (gzip.open if path.lower().endswith(".gz") else open)(path, "rb") as src, open(tmp, "wb") as out:
            header = []
            while src.peek(1)[:1] == b"#":
                header.append(src.readline())
            _write(src, out, header)
            out.flush()
            _fsync(out.fileno())
        rows = pyarrow.parquet.ParquetFile(tmp)
        with rows:
            if rows.metadata.num_rows != _count(path) - len(header):
                raise ValueError("the copy is not complete")
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    os.replace(tmp, target)
    if not keep:
        os.remove(path)
    return target


def _count(path: str) -> int:
    """Lines of a file."""
    n = 0
    with (gzip.open if path.lower().endswith(".gz") else open)(path, "rb") as f:
        while block := f.read(1 << 20):
            n += block.count(b"\n")
    return n


def read(path: str) -> tuple[list[str], list[np.ndarray]]:
    """Header lines without the '#', and the columns."""
    try:
        import pyarrow.parquet
    except ImportError:
        raise ValueError("Parquet files need the package pyarrow: pip install pyarrow") from None
    with pyarrow.parquet.ParquetFile(path) as f:
        meta: dict[bytes, Any] = f.schema_arrow.metadata or {}
        table = f.read(columns=list(COLUMNS))
    header = [line[1:].strip() for line in meta.get(HEADER, b"").decode("utf-8").splitlines()]
    return header, [table[k].to_numpy().astype(np.float64) for k in COLUMNS]


def to_csv(path: str) -> str:
    """x.parquet -> x.csv, as it was before."""
    import pyarrow.parquet

    target = path[: -len(".parquet")] + ".csv"
    with pyarrow.parquet.ParquetFile(path) as f, open(target, "xb") as out:
        out.write((f.schema_arrow.metadata or {}).get(HEADER, b""))
        for batch in f.iter_batches(200_000, columns=list(COLUMNS)):
            np.savetxt(out, np.column_stack([c.to_numpy(zero_copy_only=False) for c in batch.columns]), delimiter=",", fmt=FORMAT)
    return target


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__)
        return 2
    for p in paths:
        if p.lower().endswith("_events.csv"):
            continue
        print(p, "->", to_csv(p) if p.lower().endswith(".parquet") else convert(p, keep=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

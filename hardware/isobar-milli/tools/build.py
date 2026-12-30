"""Rebuild everything that depends on the model: print files, fit check, figures.

    python tools/build.py               all
    python tools/build.py --no-render   print files and fit check only
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

if __name__ == "__main__":
    import check_fit
    import isobar_milli
    isobar_milli.export_parts(HERE.parent)
    print("stl/ and step/ written\n")
    if check_fit.main():
        sys.exit(1)
    if "--no-render" in sys.argv:
        print("\nimages/ not rebuilt")
    else:
        import render
        render.render()

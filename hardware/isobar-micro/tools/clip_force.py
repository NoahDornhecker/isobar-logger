"""Finite-element estimate of the force needed to pull the lid straight off its four snap tongues.

    pip install -r tools/requirements-fem.txt
    python tools/clip_force.py                    PETG, 1.7 GPa
    python tools/clip_force.py --modulus 3.0      PLA
    python tools/clip_force.py --bead 0.7

Linear elastic, all four beads loaded at once, quasi-static friction 0.3. The spread over
+-0.1 mm of print tolerance is larger than the numerical error: a guide, not a rating.
"""
import argparse
import pathlib
import sys
import tempfile

import cadquery as cq
import gmsh
import numpy as np
import pypardiso
from skfem import Basis, ElementTetP2, ElementVector, FacetBasis, LinearForm, MeshTet
from skfem.models.elasticity import lame_parameters, linear_elasticity

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import isobar_micro as c  # noqa: E402


def tet_mesh(part, z0, z1, h):
    """Tetrahedra, size h along the long walls and 1.8 mm elsewhere."""
    with tempfile.TemporaryDirectory() as tmp:
        f = str(pathlib.Path(tmp) / "part.step")
        cq.exporters.export(part, f)
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(f)
    gmsh.model.occ.synchronize()
    fld, ids = gmsh.model.mesh.field, []
    for y0, y1 in ((-c.OY - .1, -c.YI + .1), (c.YI - .1, c.OY + .1)):
        ids.append(fld.add("Box"))
        for k, v in dict(VIn=h, VOut=1.8, XMin=4, XMax=c.X1 - 1, YMin=y0, YMax=y1, ZMin=z0, ZMax=z1, Thickness=4).items():
            fld.setNumber(ids[-1], k, v)
    m = fld.add("Min")
    fld.setNumbers(m, "FieldsList", ids)
    fld.setAsBackgroundMesh(m)
    for k in ("ExtendFromBoundary", "FromPoints", "FromCurvature"):
        gmsh.option.setNumber("Mesh.MeshSize" + k, 0)
    gmsh.option.setNumber("Mesh.Algorithm3D", 10)
    gmsh.model.mesh.generate(3)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    index = np.zeros(int(tags.max()) + 1, int)
    index[tags.astype(int)] = np.arange(len(tags))
    tets = index[gmsh.model.mesh.getElementsByType(4)[1].astype(int).reshape(-1, 4)]
    gmsh.finalize()
    used, inv = np.unique(tets, return_inverse=True)
    return MeshTet(np.ascontiguousarray(xyz.reshape(-1, 3)[used].T), np.ascontiguousarray(inv.reshape(tets.shape).T))


def solve(mesh, modulus, patch, outward, fixed):
    """Mean displacement of the bead patches [mm] and peak strain, both per newton on each of the four beads."""
    el = ElementVector(ElementTetP2())
    basis = Basis(mesh, el)
    stiff = linear_elasticity(*lame_parameters(modulus * 1000, .38)).assemble(basis)
    loads = []
    for x0 in c.BEAD_X:
        for side in (-1, 1):
            fb = FacetBasis(mesh, el, facets=mesh.facets_satisfying(lambda p: patch(p, x0, side), boundaries_only=True))
            loads.append(LinearForm(lambda v, w: outward * side * v[1]).assemble(fb) / np.sum(fb.dx))
    free = np.setdiff1d(np.arange(basis.N), basis.get_dofs(fixed).all())
    u = np.zeros(basis.N)
    u[free] = pypardiso.spsolve(stiff[free][:, free].tocsr(), sum(loads)[free])
    g = basis.interpolate(u).grad
    e = .5 * (g + np.swapaxes(g, 0, 1)).mean(axis=-1)                    # element means
    peak = np.quantile(np.abs(np.linalg.eigvalsh(np.moveaxis(e, -1, 0))).max(axis=1), .999)
    return np.mean([f @ u for f in loads]), peak


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modulus", type=float, default=1.7, help="Young's modulus in GPa (PETG 1.7, PLA 3.0)")
    ap.add_argument("--friction", type=float, default=.3)
    ap.add_argument("--bead", type=float, default=c.BEAD)
    ap.add_argument("--mesh", type=float, default=.5, help="element size at the joint in mm")
    a = ap.parse_args()
    lip, z_low = c.YI + c.LIP_T, c.SPLIT + c.BEAD_Z
    near = lambda p, x0: abs(p[0] - x0) < c.BEAD_L / 2 + .1

    def on_lid(p, x0, side):                       # the lid rides on the bead just below its groove
        return (abs(side * p[1] - lip - c.FIT) < .02) & near(p, x0) & (p[2] > c.SPLIT + .1) & (p[2] < z_low + .1)

    def on_base(p, x0, side):
        return (abs(side * p[1] - lip - a.bead) < .02) & near(p, x0) & (abs(p[2] - z_low - a.bead - .05) < .06)

    lid, e_lid = solve(tet_mesh(c.make_lid(engrave=False), c.SPLIT - .1, c.TOTAL - 1, a.mesh), a.modulus, on_lid, 1, lambda p: p[2] > c.TOTAL - .01)
    base, e_base = solve(tet_mesh(c.make_base(bead=a.bead), c.TONGUE_Z - .5, c.SPLIT + c.LIP_H, a.mesh), a.modulus, on_base, -1, lambda p: p[2] < .01)
    off, on = np.tan(np.pi / 4 + np.arctan(a.friction)), np.tan(np.arctan(1 / 1.35) + np.arctan(a.friction))
    print(f"bead {a.bead} x {c.BEAD_L:g} mm, fit {c.FIT} mm, E = {a.modulus} GPa, friction {a.friction}; stiffness lid {1 / lid:.0f}, tongue {1 / base:.0f} N/mm")
    for d in (-.2, -.1, 0, .1):
        over = a.bead - c.FIT + d
        n = over / (lid + base)
        print(f"  overlap {over:.2f} mm: {n:5.1f} N sideways per bead, strain tongue {100 * n * e_base:.1f} % lid {100 * n * e_lid:.1f} %, about {4 * n * off:4.0f} N to pull the lid off, {4 * n * on:3.0f} N to press it on")


if __name__ == "__main__":
    main()

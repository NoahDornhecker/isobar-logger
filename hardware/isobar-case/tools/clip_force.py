"""Finite-element estimate of the force needed to pull the lid straight off the snap beads.

    pip install -r tools/requirements-fem.txt
    python tools/clip_force.py                    PETG, 1.7 GPa
    python tools/clip_force.py --modulus 3.0      PLA
    python tools/clip_force.py --bead 0.5        the first print

Linear elastic, all four beads loaded at once. The spread over +-0.1 mm of print tolerance
is larger than the numerical error, so treat the result as a guide, not as a rating.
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
import isobar_case as c  # noqa: E402


def tet_mesh(part, z0, z1, h):
    """Tetrahedra, size h around the snap joint and 3 mm elsewhere."""
    with tempfile.TemporaryDirectory() as tmp:
        f = str(pathlib.Path(tmp) / "part.step")
        cq.exporters.export(part, f)
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(f)
    gmsh.model.occ.synchronize()
    fld, ids = gmsh.model.mesh.field, []
    for y0, y1 in ((-c.OFF - .1, -.3), (c.PCB_W + .3, c.PCB_W + c.OFF + .1)):
        ids.append(fld.add("Box"))
        for k, v in dict(VIn=h, VOut=3, XMin=2, XMax=c.PCB_L - 2, YMin=y0, YMax=y1, ZMin=z0, ZMax=z1, Thickness=5).items():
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


def compliance(mesh, modulus, patch, outward, fixed):
    """Mean displacement of the bead patches [mm] per newton on each of the four beads."""
    el = ElementVector(ElementTetP2())
    basis = Basis(mesh, el)
    stiff = linear_elasticity(*lame_parameters(modulus * 1000, .38)).assemble(basis)
    loads = []
    for x0 in (c.PCB_L * .27, c.PCB_L * .73):
        for side in (0, 1):
            fb = FacetBasis(mesh, el, facets=mesh.facets_satisfying(lambda p: patch(p, x0, side), boundaries_only=True))
            sign = outward * (-1 if side == 0 else 1)
            loads.append(LinearForm(lambda v, w: sign * v[1]).assemble(fb) / np.sum(fb.dx))
    free = np.setdiff1d(np.arange(basis.N), basis.get_dofs(fixed).all())
    u = np.zeros(basis.N)
    u[free] = pypardiso.spsolve(stiff[free][:, free].tocsr(), sum(loads)[free])
    return np.mean([f @ u for f in loads])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modulus", type=float, default=1.7, help="Young's modulus in GPa (PETG 1.7, PLA 3.0)")
    ap.add_argument("--friction", type=float, default=.3)
    ap.add_argument("--bead", type=float, default=c.BEAD)
    ap.add_argument("--length", type=float, default=c.BEAD_L)
    ap.add_argument("--mesh", type=float, default=.8, help="element size at the joint in mm")
    a = ap.parse_args()
    c.BEAD, c.BEAD_L, c.GROOVE = a.bead, a.length, max(c.GROOVE, a.bead + .02)
    lip, z_bead = c.CLR + c.LIP_T, c.SPLIT + 2.2
    near = lambda p, x0: abs(p[0] - x0) < a.length / 2 + .15

    def on_lid(p, x0, side):                       # the lid rides on the bead just below its groove
        y = -lip - c.FIT if side == 0 else c.PCB_W + lip + c.FIT
        return (abs(p[1] - y) < .02) & near(p, x0) & (p[2] > c.SPLIT + .55) & (p[2] < z_bead - a.bead - .19)

    def on_base(p, x0, side):
        y = -lip - a.bead if side == 0 else c.PCB_W + lip + a.bead
        return (abs(p[1] - y) < .02) & near(p, x0) & (abs(p[2] - z_bead) < .3)

    lid = compliance(tet_mesh(c.make_lid(engrave=False), c.SPLIT - .1, c.SPLIT + 5.5, a.mesh), a.modulus, on_lid, 1, lambda p: p[2] > c.TOTAL - .01)
    base = compliance(tet_mesh(c.make_base(), c.SPLIT - 2, c.SPLIT + 4, a.mesh), a.modulus, on_base, -1, lambda p: p[2] < .01)
    slope = np.arctan((a.bead + .01) / (a.bead + .05)) + np.arctan(a.friction)
    print(f"bead {a.bead} x {a.length:g} mm, fit {c.FIT} mm, E = {a.modulus} GPa, friction {a.friction}")
    for d in (-.1, 0, .1):
        over = a.bead - c.FIT + d
        n = over / (lid + base)
        print(f"  overlap {over:.2f} mm: {n:5.1f} N sideways per bead, about {4 * n * np.tan(slope):4.0f} N to pull the lid off")


if __name__ == "__main__":
    main()

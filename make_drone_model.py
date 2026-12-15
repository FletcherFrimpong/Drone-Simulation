"""Builds maps/drone.glb, the X500 drawn in Google's "Real city" view, from the same mesh files Gazebo uses.

The parts are placed exactly as PX4's model.sdf places them, then the whole drone is turned from Gazebo's
z-up, x-forward frame into glTF's y-up frame, with its nose along -z (glTF "forward").

    .venv/bin/python make_drone_model.py
"""
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import trimesh
from trimesh.transformations import euler_matrix, translation_matrix

HERE = Path(__file__).parent
MODEL = HERE / "PX4-Autopilot/Tools/simulation/gz/models/x500_base"
OUT = HERE / "maps/drone.glb"
FRAME, MOTOR, PROP = [70, 74, 82, 255], [255, 140, 30, 255], [235, 238, 242, 255]


def pose(text):
    x, y, z, roll, pitch, yaw = (float(v) for v in (text or "0 0 0 0 0 0").split())
    return translation_matrix([x, y, z]) @ euler_matrix(roll, pitch, yaw, "sxyz")


def part(uri, scale):
    loaded = trimesh.load(MODEL / "meshes" / Path(uri).name, force="mesh")
    loaded.apply_scale(scale)
    if len(loaded.faces) > 40000:                     # the frame is 179k triangles: far more than a map marker needs
        loaded.merge_vertices()                       # joined up first, or the simplifier crushes the thin carbon plates to nothing
        loaded = loaded.simplify_quadric_decimation(face_count=30000)
    colour = PROP if uri.endswith(".stl") else MOTOR if "5010" in uri else FRAME
    loaded.visual = trimesh.visual.ColorVisuals(loaded, face_colors=colour)
    if colour is FRAME:                               # the frame's mesh faces both ways in places: draw both sides so none goes missing
        loaded = trimesh.Trimesh(vertices=loaded.vertices, faces=np.vstack([loaded.faces, loaded.faces[:, ::-1]]), process=False)
        loaded.visual = trimesh.visual.ColorVisuals(loaded, face_colors=colour)
    return loaded


def main():
    sdf = ET.parse(MODEL / "model.sdf").getroot().find("model")
    scene = trimesh.Scene()
    for link in sdf.findall("link"):
        at_link = pose(link.findtext("pose"))
        for visual in link.findall("visual"):
            mesh = visual.find("geometry/mesh")
            if mesh is None:
                continue
            scale = [float(v) for v in (mesh.findtext("scale") or "1 1 1").split()]
            piece = part(mesh.findtext("uri"), scale)
            scene.add_geometry(piece, transform=at_link @ pose(visual.findtext("pose")))
    # Gazebo: x forward, y left, z up  ->  glTF: -z forward, x right, y up
    to_gltf = np.array([[0, -1, 0, 0], [0, 0, 1, 0], [-1, 0, 0, 0], [0, 0, 0, 1]], dtype=float)
    scene.apply_transform(to_gltf)
    OUT.write_bytes(scene.export(file_type="glb"))
    lo, hi = scene.bounds
    print(f"{OUT.relative_to(HERE)}: {len(scene.geometry)} parts, {OUT.stat().st_size // 1024} kB, size {np.round(hi - lo, 2)} m")


if __name__ == "__main__":
    main()

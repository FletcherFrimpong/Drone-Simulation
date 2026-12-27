"""Builds the X500 drawn in the cockpit's Google 3D views, from the same mesh files Gazebo uses.

    maps/drone_body.glb   frame, legs and motors (everything that doesn't spin)
    maps/prop_ccw.glb     one propeller, centred on its motor shaft (rotors 0 and 1 turn counter-clockwise)
    maps/prop_cw.glb      the same for rotors 2 and 3
    maps/prop_blur.glb    a see-through disc: how a spinning propeller looks on camera
    maps/shadow.glb       a soft shadow laid on the ground under the drone
    maps/drone_parked.glb the whole drone in one model, blades still
    maps/drone_flying.glb the whole drone in one model, propellers as blurred discs

The page draws the body and spins the four propellers itself, since Google's map can't play glTF animations.
Parts are placed exactly as PX4's model.sdf places them, then turned from Gazebo's z-up, x-forward frame into
glTF's y-up frame. Materials are plain glTF PBR (colour, metal, roughness), the only kind Google's map supports.

    .venv/bin/python make_drone_model.py
"""
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import trimesh
from trimesh.transformations import euler_matrix, translation_matrix
from trimesh.visual.material import PBRMaterial

HERE = Path(__file__).parent
MODEL = HERE / "PX4-Autopilot/Tools/simulation/gz/models/x500_base"
OUT = HERE / "maps"
# Gazebo: x forward, y left, z up  ->  glTF: -z forward, x right, y up
TO_GLTF = np.array([[0, -1, 0, 0], [0, 0, 1, 0], [-1, 0, 0, 0], [0, 0, 0, 1]], dtype=float)

CARBON = PBRMaterial(name="carbon", baseColorFactor=[0.13, 0.135, 0.15, 1], metallicFactor=0.1, roughnessFactor=0.4, doubleSided=True)   # some frame faces point inwards: drawn from both sides
MOTOR = PBRMaterial(name="anodised", baseColorFactor=[0.72, 0.74, 0.78, 1], metallicFactor=0.3, roughnessFactor=0.35)   # less metal: Google's map has no sky reflection, so full metal draws black
PROP = PBRMaterial(name="prop", baseColorFactor=[0.1, 0.1, 0.11, 1], metallicFactor=0.1, roughnessFactor=0.45)
SHADOW = PBRMaterial(name="shadow", baseColorFactor=[0, 0, 0, 0.45], metallicFactor=0.0, roughnessFactor=1.0, alphaMode="BLEND", doubleSided=True)
def see_through(name, alpha):
    return PBRMaterial(name=name, baseColorFactor=[0.11, 0.11, 0.12, alpha], metallicFactor=0.0, roughnessFactor=0.6,
                       alphaMode="BLEND", doubleSided=True)


BLUR_LAYERS = (                         # (inner, outer radius as a share of the blade, angle covered, see-through colour)
    (0.0, 1.0, 360, see_through("blur", 0.20)),           # the whole sweep, faint
    (0.0, 0.55, 360, see_through("blur_hub", 0.16)),      # denser towards the hub, where the blades are wide
    (0.92, 1.0, 360, see_through("blur_tips", 0.22)),     # the ring the tips trace
    (0.12, 0.95, 22, see_through("blur_ghost", 0.22)),    # a ghost of each blade, smeared along the way it turns
)


def sector(r0, r1, degrees, start=0.0, n=48):
    """A flat ring or wedge in the x-y plane: from radius r0 to r1, over the given angle from start (degrees)."""
    a = np.radians(np.linspace(start, start + degrees, max(2, round(n * degrees / 360)) + 1))
    inner = np.column_stack([r0 * np.cos(a), r0 * np.sin(a), np.zeros(len(a))])
    outer = np.column_stack([r1 * np.cos(a), r1 * np.sin(a), np.zeros(len(a))])
    verts = np.vstack([inner, outer])
    k = len(a)
    faces = [[i, k + i, k + i + 1] for i in range(k - 1)] + [[i, k + i + 1, i + 1] for i in range(k - 1)]
    return trimesh.Trimesh(vertices=verts, faces=faces, process=False)


def blur_disc(radius, clockwise):
    """How a spinning two-blade propeller looks on camera, from plain see-through layers (Google's map draws only plain
    colours on a model, so a picture with see-through parts can't be used): a faint disc, denser at the hub, the ring
    the tips trace and a ghost of the two blades. Each layer sits a fraction of a millimetre above the last so they
    don't flicker against each other. A clockwise rotor's ghost leans the other way."""
    parts = []
    for i, (r0, r1, degrees, material) in enumerate(BLUR_LAYERS):
        for start in ((0, 180) if degrees < 360 else (0,)):
            piece = sector(r0 * radius, r1 * radius, degrees, start=(-start - degrees) if clockwise else start)
            piece.apply_translation([0, 0, -0.016 + 0.0004 * i])          # level with the blades
            parts.append(painted(piece, material))
    return parts


def pose(text):
    x, y, z, roll, pitch, yaw = (float(v) for v in (text or "0 0 0 0 0 0").split())
    return translation_matrix([x, y, z]) @ euler_matrix(roll, pitch, yaw, "sxyz")


def painted(mesh, material, both_sides=False):
    # both_sides is kept for the callers; the frame's material is drawn from both sides by glTF's doubleSided setting
    # instead of copying every face backwards, which doubled the triangles Google's map had to draw
    mesh.visual = trimesh.visual.TextureVisuals(material=material)
    return mesh


def part(uri, scale):
    loaded = trimesh.load(MODEL / "meshes" / Path(uri).name, force="mesh")
    loaded.apply_scale(scale)
    # the frame alone is 179k triangles, far more than a map model needs: every part is simplified so the whole drone
    # stays near 20k (joined up first, or the simplifier crushes the thin carbon plates to nothing)
    if len(loaded.faces) > 1200:
        loaded.merge_vertices()
        target = 2000 if uri.endswith(".stl") else 8000 if len(loaded.faces) > 40000 else max(600, len(loaded.faces) // 6)   # .stl: a propeller
        loaded = loaded.simplify_quadric_decimation(face_count=target)
    if uri.endswith(".stl"):
        return painted(loaded, PROP)
    return painted(loaded, MOTOR if "5010" in uri else CARBON, both_sides="5010" not in uri)


def save(scene, name):
    scene.apply_transform(TO_GLTF)
    (OUT / name).write_bytes(scene.export(file_type="glb", include_normals=True))
    print(f"maps/{name}: {len(scene.geometry)} parts, {(OUT / name).stat().st_size // 1024} kB")


def main():
    sdf = ET.parse(MODEL / "model.sdf").getroot().find("model")
    body, props, rotors, frame = trimesh.Scene(), {}, [], []
    for link in sdf.findall("link"):
        at_link = pose(link.findtext("pose"))
        for visual in link.findall("visual"):
            mesh = visual.find("geometry/mesh")
            if mesh is None:
                continue
            uri = mesh.findtext("uri")
            piece = part(uri, [float(v) for v in (mesh.findtext("scale") or "1 1 1").split()])
            if uri.endswith(".stl"):                  # a propeller: kept apart, placed relative to its own shaft
                props.setdefault(Path(uri).stem.split("_")[-1], (piece, pose(visual.findtext("pose"))))
                rotors.append((link.get("name"), at_link[:3, 3].round(3).tolist(), Path(uri).stem.split("_")[-1]))
                frame.append(("prop", Path(uri).stem.split("_")[-1], at_link))
            else:
                body.add_geometry(piece, transform=at_link @ pose(visual.findtext("pose")))
                frame.append(("body", piece, at_link @ pose(visual.findtext("pose"))))
    save(body, "drone_body.glb")
    radius = 0
    for turn, (piece, on_shaft) in props.items():
        scene = trimesh.Scene()
        scene.add_geometry(piece, transform=on_shaft)
        radius = max(radius, float(np.linalg.norm(scene.bounds[:, :2], axis=1).max()))
        save(scene, f"prop_{turn}.glb")
    save(trimesh.Scene(blur_disc(radius, clockwise=False)), "prop_blur.glb")
    # a soft shadow laid flat on the ground under the drone: Google's map draws no shadows for added models, and without
    # one a drone sitting on the ground looks as if it's hovering. Three stacked discs make the edge fade out.
    shadow = trimesh.Scene()
    for r, z in ((0.30, 0.0), (0.24, 0.001), (0.17, 0.002)):
        shadow.add_geometry(painted(trimesh.creation.cylinder(radius=r, height=0.0005, sections=48).apply_translation([0, 0, z]), SHADOW))
    save(shadow, "shadow.glb")
    # the whole drone as one model, parked (blades still) and flying (blurred discs): the page then moves one model per
    # step instead of nine, which lets Google's map keep drawing it at a faster, smoother step
    for name, spinning in (("drone_parked.glb", False), ("drone_flying.glb", True)):
        whole = trimesh.Scene()
        for kind, what, at in frame:
            if kind == "body":
                whole.add_geometry(what, transform=at)
            elif spinning:
                for layer in blur_disc(radius, clockwise=what == "cw"):
                    whole.add_geometry(layer, transform=at)
            else:
                piece, on_shaft = props[what]
                whole.add_geometry(piece, transform=at @ on_shaft)
        save(whole, name)
    print("rotors (link, position in body frame, turn):", rotors)


if __name__ == "__main__":
    main()

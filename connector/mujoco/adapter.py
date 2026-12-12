"""ACOne MJCF generator and MuJoCo 3.3 engine. Importing this module needs no GL."""

from xml.etree import ElementTree as ET

from rc_connector_sdk.actions import ARMS
from rc_sim.entry import camera_axes
from rc_sim.model import JOINTS


def numbers(values):
    return " ".join(map(str, values))


def build_xml(work, spec):
    # The pinned export uses identity visual and inertia orientations and identical
    # collision/visual meshes. Fail on changed conventions rather than guess frames.
    robot = ET.parse(work / "acone.urdf")
    root = ET.Element("mujoco", model="ACone")
    add = ET.SubElement
    add(root, "compiler", angle="radian", meshdir="meshes", balanceinertia="true")
    add(root, "option", integrator="implicitfast")
    width, height = spec["resolution"]
    visual = add(root, "visual")
    add(visual, "global", offwidth=str(width), offheight=str(height))
    assets, world = add(root, "asset"), add(root, "worldbody")
    actuators = add(root, "actuator")
    light = add(world, "light", pos="0 0 1.8", dir="0 0 -1")
    profile = spec.get("mujoco_render", "standard")
    if profile == "fast":
        add(visual, "quality", offsamples="0")
        light.set("castshadow", "false")
    elif profile != "standard":
        raise ValueError(f"unknown MuJoCo render profile: {profile}")
    add(
        world,
        "geom",
        name="table",
        type="box",
        pos=numbers(spec["table"]),
        size=".4 .55 .025",
        rgba=".55 .48 .40 1",
        contype="2",
        conaffinity="3",
    )
    cube = add(world, "body", name="cube", pos=numbers(spec["cube"]))
    add(cube, "freejoint")
    add(
        cube,
        "geom",
        type="box",
        size=".025 .025 .025",
        mass=".06",
        rgba=".88 .2 .1 1",
        contype="2",
        conaffinity="3",
    )
    bodies = {"base_link": add(world, "body", name="base_link")}
    for i, joint in enumerate(spec["joints"]):
        k = i % 8
        parent = "base_link" if k == 0 else spec["joints"][i - 1 if k < 7 else i - 2]["link"]
        body = add(
            bodies[parent],
            "body",
            name=joint["link"],
            pos=numbers(joint["xyz"]),
            euler=numbers(joint["rpy"]),
            gravcomp="1",
        )
        bodies[joint["link"]] = body
        bounds = numbers([joint["lower"], joint["upper"]])
        add(
            body,
            "joint",
            name=joint["name"],
            type="hinge" if k < 6 else "slide",
            axis=numbers(joint["axis"]),
            limited="true",
            range=bounds,
            armature=".005",
            damping=".15",
        )
        add(
            actuators,
            "position",
            name=joint["name"],
            joint=joint["name"],
            kp=str(spec["stiffness"][k]),
            kv=str(spec["damping"][k]),
            ctrllimited="true",
            ctrlrange=bounds,
            forcelimited="true",
            forcerange=numbers([-joint["effort"], joint["effort"]]),
        )
    for name, body in bodies.items():
        link = robot.find(f"link[@name='{name}']")
        inertia = link.find("inertial/inertia")
        origin = link.find("inertial/origin")
        mesh = link.find("visual/geometry/mesh").get("filename")
        if (
            mesh != f"meshes/{name}.STL"
            or not (work / mesh).is_file()
            or link.find("collision/geometry/mesh").get("filename") != mesh
            or any(float(n) for n in origin.get("rpy").split())
        ):
            raise ValueError(f"unexpected link geometry: {name}")
        add(
            body,
            "inertial",
            pos=origin.get("xyz"),
            mass=link.find("inertial/mass").get("value"),
            fullinertia=numbers(inertia.get(k) for k in ("ixx", "iyy", "izz", "ixy", "ixz", "iyz")),
        )
        add(assets, "mesh", name=name, file=f"{name}.STL")
        add(
            body,
            "geom",
            type="mesh",
            mesh=name,
            rgba=link.find("visual/material/color").get("rgba"),
            friction="1.2 .005 .0001",
            contype="1",
            conaffinity="2",
        )
    for name, camera in spec["cameras"].items():
        add(
            bodies[camera["parent"]],
            "camera",
            name=name,
            pos=numbers(camera["position"]),
            xyaxes=numbers(camera_axes(camera)[:2].ravel()),
            fovy=str(camera["fovy"]),
        )
    return root


def convert(work, spec):
    import mujoco

    spec.update(scene="scene.xml", version=mujoco.__version__)
    path = work / spec["scene"]
    ET.ElementTree(build_xml(work, spec)).write(path, encoding="utf-8")
    mujoco.MjModel.from_xml_path(str(path))


class Engine:
    def __init__(self, folder, spec, physics_hz, gui=False):
        import mujoco

        self.api = mujoco
        if spec["version"] != mujoco.__version__:
            raise ValueError("MuJoCo version differs from scene. Re-run prepare with the current engine.")
        self.model = m = mujoco.MjModel.from_xml_path(str(folder / spec["scene"]))
        m.opt.timestep = 1 / physics_hz
        self.data = d = mujoco.MjData(m)
        self._bind(m)
        d.qpos[self.pos] = spec["home"]
        d.ctrl[self.ctrl] = spec["home"]
        mujoco.mj_forward(m, d)
        width, height = spec["resolution"]
        self.renderer = mujoco.Renderer(m, height=height, width=width)
        self.owns_renderer = True
        self.cameras = list(spec["cameras"])
        self.viewer = None
        if gui:
            import mujoco.viewer

            try:
                self.viewer = mujoco.viewer.launch_passive(m, d)
            except BaseException:
                self.renderer.close()
                raise

    def _bind(self, m):
        import mujoco

        for i, name in enumerate(JOINTS):
            joint, actuator = m.joint(name), m.actuator(name)
            kind = mujoco.mjtJoint.mjJNT_HINGE if i % 8 < 6 else mujoco.mjtJoint.mjJNT_SLIDE
            if (
                joint.type[0] != kind
                or actuator.trntype[0] != mujoco.mjtTrn.mjTRN_JOINT
                or actuator.trnid[0] != joint.id
            ):
                raise ValueError(f"unexpected actuator transmission for {name}")
        self.pos = [m.joint(n).qposadr[0] for n in JOINTS]
        self.vel = [m.joint(n).dofadr[0] for n in JOINTS]
        self.ctrl = [m.actuator(n).id for n in JOINTS]

    @classmethod
    def from_live(cls, model, data, renderer):
        from rc_sim.model import CAMERAS

        self = cls.__new__(cls)
        self.model, self.data, self.renderer = model, data, renderer
        self.owns_renderer, self.viewer, self.cameras = False, None, CAMERAS
        self._bind(model)
        return self

    def sample(self):
        d = self.data
        return d.qpos[self.pos], d.qvel[self.vel], d.qfrc_actuator[self.vel]

    def apply(self, commands):
        target = self.data.ctrl[self.ctrl]
        for i, arm in enumerate(ARMS):
            if arm in commands:
                target[i * 8 : i * 8 + 8] = commands[arm]
        self.data.ctrl[self.ctrl] = target

    @property
    def sim_time(self):
        return self.data.time

    def diagnostics(self):
        return dict(cube=self.data.body("cube").xpos.tolist(), contacts=int(self.data.ncon))

    def is_running(self):
        return self.viewer is None or self.viewer.is_running()

    def step(self, render):
        if render and self.viewer:
            self.viewer.sync()
        self.api.mj_step(self.model, self.data)
        # mj_step integrates qpos/qvel last. Refresh effort and camera transforms
        # for the reported step, without advancing time a second time.
        self.api.mj_forward(self.model, self.data)
        if not render:
            return {}
        return self.frames()

    def frames(self):
        result = {}
        for name in self.cameras:
            self.renderer.update_scene(self.data, camera=name)
            result[name] = self.renderer.render().copy()
        return result

    def close(self):
        if self.viewer:
            self.viewer.close()
        if self.owns_renderer:
            self.renderer.close()

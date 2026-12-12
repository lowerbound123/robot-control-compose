"""Isaac Sim 5.1. Kit modules must be imported only after SimulationApp."""

import math
import numpy as np

from rc_connector_sdk.actions import ARMS
from rc_sim.entry import camera_axes
from rc_sim.model import JOINTS


def start_app(gui):
    import sys
    from isaacsim import SimulationApp

    # Kit should not parse the bridge CLI as an application file or extension flags.
    sys.argv = sys.argv[:1]
    return SimulationApp({"headless": not gui, "renderer": "RaytracedLighting"})


def convert(work, spec):
    app = start_app(False)
    try:
        import omni.kit.commands
        from isaacsim.asset.importer.urdf import _urdf
        from pxr import Usd, UsdGeom, UsdPhysics, UsdLux, Gf

        config = _urdf.ImportConfig()
        config.fix_base = True
        config.make_default_prim = True
        config.self_collision = False
        config.distance_scale = 1.0
        config.merge_fixed_joints = False
        target = work / "robot.usd"
        ok, _ = omni.kit.commands.execute(
            "URDFParseAndImportFile",
            urdf_path=str(work / "acone.urdf"),
            import_config=config,
            dest_path=str(target),
        )
        if not ok or not target.exists():
            raise RuntimeError("Isaac URDF import failed")
        spec.update(scene="scene.usda", version="5.1.0")
        stage = Usd.Stage.CreateNew(str(work / spec["scene"]))
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        world = UsdGeom.Xform.Define(stage, "/World").GetPrim()
        stage.SetDefaultPrim(world)
        robot = stage.DefinePrim("/World/ACone", "Xform")
        robot.GetReferences().AddReference("./robot.usd")
        prims = list(Usd.PrimRange(robot))
        paths = {p.GetName(): str(p.GetPath()) for p in prims}
        roots = [p for p in prims if p.HasAPI(UsdPhysics.ArticulationRootAPI)]
        if len(roots) != 1 or not set(JOINTS).issubset(paths):
            raise ValueError("expected one ACOne articulation and 16 named joints")
        spec["articulation"] = str(roots[0].GetPath())
        for name, c in spec["cameras"].items():
            c["path"] = paths[c["parent"]] + "/rc_" + name
            camera = UsdGeom.Camera.Define(stage, c["path"])
            camera.AddTranslateOp().Set(Gf.Vec3d(*c["position"]))
            axes = Gf.Matrix3d(*camera_axes(c).ravel().tolist())
            camera.AddOrientOp(UsdGeom.XformOp.PrecisionDouble).Set(axes.ExtractRotation().GetQuat())
            width, height = spec["resolution"]
            camera.CreateHorizontalApertureAttr(20.0)
            camera.CreateVerticalApertureAttr(20.0 * height / width)
            camera.CreateFocalLengthAttr(10.0 * height / width / math.tan(math.radians(c["fovy"] / 2)))
            camera.CreateClippingRangeAttr(Gf.Vec2f(0.005, 10.0))
        for name, scale, color in [
            ("table", (0.8, 1.1, 0.05), (0.55, 0.48, 0.4)),
            ("cube", (0.05, 0.05, 0.05), (0.88, 0.2, 0.1)),
        ]:
            box = UsdGeom.Cube.Define(stage, "/World/" + name)
            box.CreateSizeAttr(1.0)
            box.CreateDisplayColorAttr([Gf.Vec3f(*color)])
            box.AddTranslateOp().Set(Gf.Vec3d(*spec[name]))
            box.AddScaleOp().Set(Gf.Vec3f(*scale))
            UsdPhysics.CollisionAPI.Apply(box.GetPrim())
            if name == "cube":
                UsdPhysics.RigidBodyAPI.Apply(box.GetPrim())
                UsdPhysics.MassAPI.Apply(box.GetPrim()).CreateMassAttr(0.06)
        UsdLux.DomeLight.Define(stage, "/World/light").CreateIntensityAttr(650.0)
        stage.GetRootLayer().Save()
    finally:
        app.close()


class Engine:
    def __init__(self, folder, spec, physics_hz, gui=False):
        self.app = start_app(gui)
        try:
            self._initialize(folder, spec, physics_hz)
        except BaseException:
            self.app.close()
            raise

    def _initialize(self, folder, spec, physics_hz):
        from isaacsim.core.api import World
        from isaacsim.core.prims import SingleArticulation, SingleRigidPrim
        from isaacsim.core.utils.stage import open_stage, is_stage_loading
        from isaacsim.core.utils.types import ArticulationAction
        from isaacsim.sensors.camera import Camera

        self.action = ArticulationAction
        if not open_stage(str(folder / spec["scene"])):
            raise RuntimeError("failed to open ACOne USD")
        while is_stage_loading():
            self.app.update()
        self.world = World(stage_units_in_meters=1.0, physics_dt=1 / physics_hz, rendering_dt=1 / physics_hz)
        self.arm = self.world.scene.add(SingleArticulation(prim_path=spec["articulation"], name="acone"))
        self.cube = self.world.scene.add(SingleRigidPrim(prim_path="/World/cube", name="cube"))
        self.cameras = {
            k: Camera(prim_path=v["path"], name=k, resolution=tuple(spec["resolution"]))
            for k, v in spec["cameras"].items()
        }
        self.world.reset()
        self._bind()
        self.arm.set_joint_positions(np.array(spec["home"]), joint_indices=self.indices)
        gains = self.arm.get_articulation_controller()
        order = np.argsort(self.indices)
        gains.set_gains(
            kps=np.tile(spec["stiffness"], 2).astype(np.float32)[order],
            kds=np.tile(spec["damping"], 2).astype(np.float32)[order],
        )
        self.apply({a: spec["home"][8 * i : 8 * i + 8] for i, a in enumerate(ARMS)})
        for camera in self.cameras.values():
            camera.initialize()

    def _bind(self):
        self.indices = np.array([self.arm.get_dof_index(name) for name in JOINTS], dtype=np.int32)
        if self.arm.num_dof != len(JOINTS) or set(self.indices) != set(range(len(JOINTS))):
            raise ValueError("invalid ACOne DOF mapping")
        self.last_frame = {}

    @classmethod
    def from_live(cls, world, arm, cameras, cube):
        from isaacsim.core.utils.types import ArticulationAction

        self = cls.__new__(cls)
        self.action, self.app = ArticulationAction, None
        self.world, self.arm, self.cameras, self.cube = world, arm, cameras, cube
        self._bind()
        return self

    def sample(self):
        return tuple(
            method(joint_indices=self.indices)
            for method in (
                self.arm.get_joint_positions,
                self.arm.get_joint_velocities,
                self.arm.get_measured_joint_efforts,
            )
        )

    def apply(self, commands):
        indices, values = [], []
        for i, arm in enumerate(ARMS):
            if arm in commands:
                indices.extend(self.indices[i * 8 : i * 8 + 8])
                values.extend(commands[arm])
        self.arm.apply_action(
            self.action(
                joint_indices=np.array(indices, dtype=np.int32),
                joint_positions=np.array(values, dtype=np.float32),
            )
        )

    @property
    def sim_time(self):
        return float(self.world.current_time)

    def diagnostics(self):
        return dict(cube=self.cube.get_world_pose()[0].tolist())

    def step(self, render):
        if not self.app.is_running():
            raise RuntimeError("Isaac Sim stopped")
        self.world.step(render=render)
        return self.frames() if render else {}

    def frames(self):
        frames = {}
        for name, camera in self.cameras.items():
            frame = camera.get_current_frame()
            serial = frame.get("rendering_frame", frame.get("rendering_time"))
            if serial is None or serial == self.last_frame.get(name):
                continue
            rgba = camera.get_rgba()
            if rgba is not None and rgba.ndim == 3 and rgba.size and rgba.shape[-1] == 4:
                frames[name] = rgba[:, :, :3]
                self.last_frame[name] = serial
        return frames

    def close(self):
        if self.app is not None:
            self.app.close()

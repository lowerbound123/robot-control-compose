"""Independent native Pi05 lifecycle and configurable output gripper rules."""
import copy
from pathlib import Path
import time

from rc_policy_sdk.monitored_chunks import MonitoredAsyncChunkPolicy

from .configuration import GRIPPER_DEFAULTS, load_model_config, resolve_config_path
from .gripper import process_grippers


class AsyncPi05Policy(MonitoredAsyncChunkPolicy):
    def __init__(self, config, *, policy_config=None, backend=None, project_root=None):
        self.model_config = copy.deepcopy(config)
        self.policy_config = policy_config if policy_config is not None else {}
        self._config_version = None
        self.project_root = Path(project_root or Path.cwd()).resolve()
        if backend is None:
            from .backend import Pi05Backend
            backend = Pi05Backend(self.model_config, record_stage=self.prediction_stage)
        execution = self.model_config['execution']
        super().__init__(backend, instruction=self._task_instruction(),
                         chunk_size=execution['chunk_size'],
                         request_when_remaining=execution['request_when_remaining'],
                         inference_timeout_s=execution['inference_timeout_s'],
                         closest_point_alignment=True)
        model = self.model_config.get('model', {})
        loaded = getattr(backend, 'policy_config', None)
        metadata = dict(checkpoint=model.get('checkpoint'), device=model.get('device'),
                        model_horizon=model.get('chunk_size'),
                        action_mode=self.model_config.get('actions', {}).get('representation'),
                        num_inference_steps=getattr(loaded, 'num_inference_steps', None),
                        model_dtype=getattr(loaded, 'dtype', None))
        self._record(left_gripper_raw='[]', right_gripper_raw='[]',
                     **{key: value if type(value) is int else str(value)[:512]
                        for key, value in metadata.items() if value is not None})

    def _task_instruction(self):
        task = self.policy_config.get('params', {}).get('task')
        return self.model_config['runtime']['instruction'] if task is None else task

    def _launch(self, state, images, runtime):
        params = self.policy_config.get('params', {})
        # There is one owned prediction at a time; reset drains it before a new
        # launch can replace this detached snapshot of immutable scalar values.
        self._prediction_rules = {name.removeprefix('gripper_'): params.get(name, default)
                                  for name, default in GRIPPER_DEFAULTS.items()}
        super()._launch(state, images, runtime)

    def _predict(self, qpos, images, instruction):
        rules = self._prediction_rules
        actions, _ = super()._predict(qpos, images, instruction)
        processed = process_grippers(actions, **rules)
        self._record(left_gripper_raw=str(actions[:, 6].tolist()),
                     right_gripper_raw=str(actions[:, 13].tolist()))
        # Include postprocessing in the existing inference completion deadline.
        return processed, time.monotonic()

    def step(self, state, action_chunk, images, *, runtime):
        if self._closed:
            raise RuntimeError('policy is closed')
        if self._failure is not None:
            raise self._failure
        version = getattr(runtime, 'config_version', None)
        task_changed = self._task_instruction() != self.instruction
        if self._epoch is not None and runtime.control_epoch != self._epoch:
            if (runtime.control_epoch < self._epoch or version is None or self._config_version is None
                    or version <= self._config_version):
                raise RuntimeError('control epoch changed without reset or a newer configuration')
            if len(action_chunk) and not task_changed:
                raise RuntimeError('new configuration epoch must discard the old action chunk')
            # A normal hot commit invalidates old predictions, not loaded
            # weights. Drain owned work before resetting processors/cached plan.
            self.reset()
        elif task_changed:
            self.reset()
        if task_changed:
            # The in-flight result was drained before changing task/launching.
            action_chunk = []
        self._config_version = version
        return super().step(state, action_chunk, images, runtime=runtime)

    def reset(self):
        super().reset()
        self._config_version = None
        self.instruction = self._task_instruction()
        self._record(task=self.instruction[:512], left_gripper_raw='[]', right_gripper_raw='[]')

    def switch_task(self, task):
        if not isinstance(task, str) or not task.strip():
            raise ValueError('task must be a nonempty string')
        return {'params.task': task}

    def switch_model(self, config_path):
        path = resolve_config_path(config_path, self.project_root)
        load_model_config(path, project_root=self.project_root)
        return {'params.model_config_path': str(path)}

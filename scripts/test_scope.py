"""按本次改动选择回归范围。默认只运行使用 example 的用例。"""
import argparse
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
QWEN = {"qwen35_single", "qwen35_twostage"}
HISTORY = {"qwen35_history", "qwen35_history_lift2"}
A2 = {"a2_optimized", "a2_optimized_lift2"}
LLM = {"llm_direction", "llm_failure"}
OPENWAM = {"openwam_maas_acone", "openwam_maas_lift2"}
SAGE = {"sage_maas", "sage_maas_lift2"}
POLICIES = {path.parent.name for path in (ROOT / 'policy').glob('*/main.py')}


def suite(policies, interface):
    if interface:
        return ["tests"]
    paths = set()
    def add(pattern):
        matches = list((ROOT / "tests").glob(pattern))
        if not matches:
            raise ValueError(f"未找到回归用例：{pattern}")
        paths.update("tests/" + path.name for path in matches
                     if (policies & HISTORY or not path.name.startswith("test_qwen35_history_"))
                     and ("qwen35_history_lift2" in policies or not path.name.startswith("test_qwen35_history_lift2"))
                     and ("pi05_lift2" in policies or not path.name.startswith("test_pi05_lift2")))

    add("test_example_*.py")
    if policies & A2:
        for source in sorted(policies & A2):
            add(f"test_{source}.py")
        add("test_a2_optimized_worker.py")
    if policies & HISTORY:
        add("test_qwen35_history_*.py")
    if policies & (HISTORY | {"pi05_lift2"}):
        add("test_gripper_delta*.py")
    if "hold" in policies:
        paths.add("tests/test_end_to_end.py::test_real_hold_example_consumes_absolute_targets")
    if "pi05" in policies:
        add("test_pi05_*.py")
    if policies & {"pi05", "pi05_lift2"}:
        add("test_pi05_task*.py")
        add("test_pi05_alignment.py")
        add("test_pi05_monitor.py")
    if "pi05_lift2" in policies:
        add("test_pi05_lift2*.py")
    if policies & SAGE:
        add("test_sage_maas*.py")
    if policies & OPENWAM:
        add("test_openwam_maas*.py")
    if "internvla_maas" in policies:
        add("test_internvla_maas_*.py")
    if "a2_maas" in policies:
        add("test_a2_maas_*.py")
    if QWEN <= policies:
        add("test_qwen35_*.py")
    elif policies & QWEN:
        # A change to one entry should not exercise the other workflow's model backend.
        for name in ("test_qwen35_deployment.py", "test_qwen35_policies.py", "test_qwen35_worker.py"):
            add(name)
    if "llm_direction" in policies:
        for name in ("test_llm_direction.py", "test_llm_providers.py", "test_llm_worker.py", "test_policy_secrets.py"):
            add(name)
    if "llm_failure" in policies:
        add("test_llm_failure*.py")
        add("test_llm_provider_config.py")
    elif "llm_direction" in policies:
        paths.add("tests/test_llm_provider_config.py::test_setup_creates_private_profiles_only_once_and_handler_returns_only_path")

    # Shared files parameterize the two Qwen entries / provider profiles by source ID.
    excluded = set()
    for family in (QWEN, LLM, OPENWAM):
        if policies & family:
            excluded.update(family - policies)
    if policies & A2 == {"a2_optimized"}:
        excluded.add("a2_lift2_worker")
    if policies & A2 == {"a2_optimized_lift2"}:
        excluded.add("a2_acone_worker")
    options = ["-k", " and ".join("not " + name for name in sorted(excluded))] if excluded else []
    if "pi05" in policies and "qwen35_single" not in policies:
        options += ["--deselect=tests/test_pi05_runtime.py::test_pi05_closest_pair_and_qwen_time_alignment_keep_their_gripper_rules"]
    return sorted(paths) + options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--policy", nargs="+", choices=sorted(POLICIES), default=[], help="额外验证的策略来源，可列多个")
    group.add_argument("--interface", action="store_true", help="公共接口变更：运行完整 pytest 套件")
    parser.add_argument("--collect-only", action="store_true", help="只列出将运行的用例")
    args = parser.parse_args()
    policies = set(args.policy)
    packages = {"policy-sdk", "connector-sdk"}
    policy_sources = (sorted((ROOT / "policy").glob("*/src")) if args.interface else
                      [ROOT / "policy" / name / "src" for name in sorted(policies | {'hold', 'example'})
                       if (ROOT / "policy" / name / "src").is_dir()])
    # pytest 的 pythonpath 只影响主进程；真正的 host/worker 和 ROS 仿真器也必须能导入本次源码。
    sources = [ROOT / "src", *(ROOT / "packages" / p / "src" for p in sorted(packages)),
               *policy_sources,
               ROOT / "ros_ws/src/robot_control_test_sim"]
    env = os.environ.copy()
    roots = [str(path) for path in sources]
    if env.get("PYTHONPATH"):
        roots.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(roots)
    options = ["--collect-only"] if args.collect_only else []
    if env.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") == "1":
        options += ["-p", "pytest_asyncio.plugin"]
    env['RC_TEST_POLICY_SOURCES'] = os.pathsep.join(str(path) for path in policy_sources)
    os.chdir(ROOT)
    # Bundle contracts own their import environment. Run them separately from project conftest.
    for source in sorted(POLICIES if args.interface else policies):
        contract = ROOT / 'policy' / source / 'tests'
        if contract.is_dir():
            result = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-c',
                                     str(ROOT / 'policy-contract-tests/pytest.ini'), *options, str(contract)],
                                    env={**env, 'PYTHONPATH': os.pathsep.join([str(ROOT / 'packages/policy-sdk/src'),
                                                                               str(contract.parent / 'src')])})
            if result.returncode:
                raise SystemExit(result.returncode)
    os.execve(sys.executable, [sys.executable, "-m", "pytest", "-q", *options,
                               *suite(policies, args.interface)], env)


if __name__ == "__main__":
    main()

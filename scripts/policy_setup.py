"""Host-side source registration, build locations and per-source developer profiles."""
from pathlib import Path

from robot_control.policy_sources import configured_paths, resolve_policy_sources
from robot_control.yaml_config import load_yaml_config


def configuration_sources(root):
    from robot_control.config_paths import is_rc_config_name
    main = {}
    all_paths = {}
    for parent in (root, root / 'configs'):
        if not parent.exists():
            continue
        for template in sorted(parent.iterdir()):
            if not is_rc_config_name(template.name) or template.name.endswith(('.json', '.json.example')):
                continue
            target = template.with_suffix('') if template.name.endswith('.example') else template
            config = load_yaml_config(target if target.exists() else template)
            if target == root / 'rc.yaml' or target == root / 'rc.yml':
                main = config
            for name, path in configured_paths(config.get('policy_sources', {})).items():
                if name in all_paths and all_paths[name] != str(path):
                    raise ValueError(f'{name}: conflicting source paths across RC configurations')
                all_paths[name] = str(path)
    default = (root / main.get('policy_directory', 'policy')).resolve()
    return default, all_paths


def register_sources(root, context, registrations, development):
    default, configured = configuration_sources(root)
    previous = context.get('policy_sources', {})
    cli = ({name: row['host_directory'] for name, row in previous.items() if row.get('registered', True)}
           if registrations is None else {})
    for assignment in registrations or ():
        name, separator, path = assignment.partition('=')
        if not separator or name in cli:
            raise ValueError(f'invalid or duplicate --policy-source: {name}')
        cli[name] = path
    for name, path in cli.items():
        if name in configured and configured[name] != path:
            raise ValueError(f'{name}: conflicting CLI and RC source paths')
        configured[name] = path
    sources = resolve_policy_sources(default, configured, {})
    context['policy_sources'] = {name: dict(host_directory=str(sources[name].host_directory),
                                             client_directory=f'/workspace/policy-sources/{name}', registered=name in cli)
                                 for name in configured}
    context['policy_directory'] = dict(host_directory=str(default),
                                       client_directory=str(Path('/workspace') / default.relative_to(root))
                                       if default.is_relative_to(root) else '/workspace/registered-default-policy')
    dev = list(dict.fromkeys(development)) if development is not None else context.get('policy_dev', [])
    for name in dev:
        if name not in sources or not (sources[name].host_directory / 'compose.dev.yaml').is_file():
            raise ValueError(f'{name}: missing development profile')
    context['policy_dev'] = dev
    return default, sources


def mounts_override(root, context):
    mappings = list(context['policy_sources'].values())
    default = context['policy_directory']
    if Path(default['host_directory']) != root / 'policy':
        mappings.append(default)
    mounts = [dict(type='bind', source=row['host_directory'], target=row['client_directory'],
                   bind={'create_host_path': False}) for row in mappings]
    return {'services': {'robot-control': {'volumes': mounts}}}


def host_sources(root, context):
    default = Path(context.get('policy_directory', {}).get('host_directory', root / 'policy'))
    configured = {key: row['host_directory'] for key, row in context.get('policy_sources', {}).items()}
    return resolve_policy_sources(default, configured, {})


def policy_build_environment(root, directory, env):
    env.update(RC_HOST_POLICY_DIR=str(directory), RC_SDK_WHEELS=str(root / '.setup/sdk-wheels'))


def prepare_sdk_wheels(root):
    from release.build_wheels import build_wheels
    build_wheels(root / '.setup/sdk-wheels', projects=('policy-sdk',))

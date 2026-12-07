# rc-runtime is the runtime target of docker/rc.Dockerfile, including the Textual patch.
FROM rc-runtime
COPY wheels/ /opt/rc-wheels/
RUN python3 -m pip install --no-index --no-deps /opt/rc-wheels/*.whl && python3 -m pip check && \
    python3 -c 'import sys, robot_control, rc_policy_sdk, rc_connector_sdk; assert not sys._is_gil_enabled()'
WORKDIR /workspace
ENTRYPOINT []
CMD ["python3", "-m", "robot_control", "--config", "/workspace/configs/rc.mock.yaml"]

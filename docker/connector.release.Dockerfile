# connector-runtime is the selected mock, ACOne or LIFT2 dependency/ROS target.
FROM connector-runtime
ARG CONNECTOR_SOURCE
COPY wheels/rc_connector_sdk-*.whl /tmp/connector-wheels/
RUN python3 -m pip install --no-index --no-deps /tmp/connector-wheels/*.whl && python3 -m pip check
COPY connector/ /workspace/connector/${CONNECTOR_SOURCE}/

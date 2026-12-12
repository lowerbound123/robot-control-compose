import pytest
from connector_helpers import ACOneRobot, MockRobot
from robot_helpers import connect_fake, fake_ros as fake_ros, robot_config


def test_mock_partial_arm_command_holds_other_arm_and_tracks_modes():
    robot = MockRobot()
    robot.connect()
    before = robot.read_state()
    robot.execute_arms({"left": {"mode": "epos", "values": [.3, .2, .1, 0, 0, 0, -3.4]}})
    after = robot.read_state()
    assert after["eef"][:7] == pytest.approx([.3, .2, .1, 0, 0, 0, -3.4])
    assert after["qpos"][7:] == before["qpos"][7:]
    assert after["qpos"][6] == pytest.approx(-3.4)
    assert after["sequences"]["left"] > before["sequences"]["left"]
    robot.close()


def test_feedback_ready_does_not_require_images(fake_ros):
    robot = ACOneRobot(robot_config(camera_topics={"head": "camera"}))
    connect_fake(robot, fake_ros)
    try:
        assert len(robot.read_state()["qpos"]) == 14
        with pytest.raises(RuntimeError, match="camera"):
            robot.read_images()
        images, errors = robot.image_snapshot()
        assert images == {} and "head" in errors
    finally:
        robot.close()

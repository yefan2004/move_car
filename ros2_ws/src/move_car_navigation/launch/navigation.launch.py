import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    IncludeLaunchDescription,
    SetEnvironmentVariable,
)
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

def generate_launch_description():
    share = get_package_share_directory('move_car_navigation')
    bringup = get_package_share_directory('nav2_bringup')

    default_map = os.path.join(
        share, 'maps', 'room_manual_v1.yaml'
    )

    return LaunchDescription([
        SetEnvironmentVariable('ROS_DOMAIN_ID', '42'),

        DeclareLaunchArgument(
            'map',
            default_value=default_map,
            description='Full path to the occupancy grid map YAML',
        ),

        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(
                os.path.join(bringup, 'launch', 'bringup_launch.py')
            ),
            launch_arguments={
                'slam': 'False',
                'map': LaunchConfiguration('map'),
                'use_sim_time': 'True',
                'params_file': os.path.join(
                    share, 'config', 'nav2_params.yaml'
                ),
                'autostart': 'True',
            }.items(),
        ),

        Node(
            package='move_car_navigation',
            executable='cmd_vel_watchdog.py',
            name='cmd_vel_watchdog',
            output='screen',
            parameters=[{'use_sim_time': True}],
        ),
    ])

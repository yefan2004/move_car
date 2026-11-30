import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    IncludeLaunchDescription,
    SetEnvironmentVariable,
    TimerAction,
)
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch.conditions import IfCondition

def generate_launch_description():
    simulation_share = get_package_share_directory('move_car_simulation')
    navigation_share = get_package_share_directory('move_car_navigation')

    default_map = os.path.join(
        navigation_share, 'maps', 'room_manual_v1.yaml'
    )
        # 获取 RViz 配置文件的绝对路径
    rviz_config_path = os.path.join(
        simulation_share, 'config', 'rviz', 'simulation.rviz'
    )
    return LaunchDescription([
        SetEnvironmentVariable('ROS_DOMAIN_ID', '42'),

        DeclareLaunchArgument(
            'gui',
            default_value='true',
            description='Start the Gazebo GUI',
        ),
        DeclareLaunchArgument(
            'use_collision_monitor',
            default_value='true',
            description='Enable Collision Monitor safety filtering',
        ),
        DeclareLaunchArgument(
            'map',
            default_value=default_map,
            description='Full path to the occupancy grid map YAML',
        ),
        DeclareLaunchArgument(
            'rviz', 
            default_value='true', 
            description='Start RViz2',
        ),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(
                os.path.join(
                    simulation_share, 'launch', 'simulation.launch.py'
                )
            ),
            launch_arguments={
                'gui': LaunchConfiguration('gui'),
                'use_collision_monitor': LaunchConfiguration(
                    'use_collision_monitor'
                ),
            }.items(),
        ),

        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(
                os.path.join(
                    navigation_share, 'launch', 'navigation.launch.py'
                )
            ),
            launch_arguments={
                'map': LaunchConfiguration('map'),
            }.items(),
        ),

        TimerAction(
            period=3.0,
            actions=[
                Node(
                    package='rviz2',
                    executable='rviz2',
                    name='rviz2',
                    arguments=['-d', rviz_config_path],
                    parameters=[{'use_sim_time': True}],
                    condition=IfCondition(LaunchConfiguration('rviz'))
                )
            ]
        )
    ])

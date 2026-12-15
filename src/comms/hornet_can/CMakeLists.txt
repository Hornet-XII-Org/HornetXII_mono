cmake_minimum_required(VERSION 3.16)
project(hornet_can)

if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(ament_cmake REQUIRED)
find_package(ament_index_cpp REQUIRED)
find_package(rclcpp REQUIRED)
find_package(sensor_msgs REQUIRED)
find_package(std_msgs REQUIRED)
find_package(std_srvs REQUIRED)

add_library(hornet_can_core STATIC
  src/protocol.cpp
  src/thrust_map.cpp
  src/imu_assembler.cpp
  src/controller.cpp
  src/socketcan.cpp
)
target_include_directories(hornet_can_core PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>
)

add_executable(can_vehicle_bridge src/can_bridge_node.cpp)
target_link_libraries(can_vehicle_bridge hornet_can_core)
ament_target_dependencies(can_vehicle_bridge
  ament_index_cpp
  rclcpp
  sensor_msgs
  std_msgs
  std_srvs
)

install(TARGETS can_vehicle_bridge
  DESTINATION lib/${PROJECT_NAME}
)

install(PROGRAMS scripts/can_led_node.py
  DESTINATION lib/${PROJECT_NAME}
  RENAME can_led_node
)

install(DIRECTORY config launch data
  DESTINATION share/${PROJECT_NAME}
)

if(BUILD_TESTING)
  find_package(ament_cmake_gtest REQUIRED)

  ament_add_gtest(test_protocol test/test_protocol.cpp)
  target_link_libraries(test_protocol hornet_can_core)

  ament_add_gtest(test_thrust_map test/test_thrust_map.cpp)
  target_link_libraries(test_thrust_map hornet_can_core)
  target_compile_definitions(test_thrust_map PRIVATE
    HORNET_CAN_TEST_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/data/t200"
  )

  ament_add_gtest(test_controller test/test_controller.cpp)
  target_link_libraries(test_controller hornet_can_core)
  target_compile_definitions(test_controller PRIVATE
    HORNET_CAN_TEST_DATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/data/t200"
  )
endif()

ament_package()

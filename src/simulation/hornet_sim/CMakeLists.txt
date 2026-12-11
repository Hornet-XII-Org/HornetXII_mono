cmake_minimum_required(VERSION 3.8)
project(hornet_sim)
find_package(ament_cmake REQUIRED)
install(DIRECTORY config launch meshes urdf
  DESTINATION share/${PROJECT_NAME})
install(PROGRAMS scripts/mag_gauss_to_tesla.py scripts/depth_noise.py
  DESTINATION lib/${PROJECT_NAME})
ament_package()

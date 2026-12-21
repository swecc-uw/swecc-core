cmake_minimum_required(VERSION 3.25)
project(knowledge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
add_compile_options(-Wall -Wextra -Wpedantic)

find_package(PkgConfig REQUIRED)
pkg_check_modules(LIBPQ REQUIRED IMPORTED_TARGET libpq)
pkg_check_modules(RABBITMQ REQUIRED IMPORTED_TARGET librabbitmq)
find_package(nlohmann_json REQUIRED)
find_package(Threads REQUIRED)

add_library(knowledge_core STATIC src/events.cpp)
target_include_directories(knowledge_core PUBLIC src)
target_link_libraries(knowledge_core PUBLIC nlohmann_json::nlohmann_json)

add_executable(knowledge
  src/main.cpp src/capture.cpp src/consumer.cpp src/health.cpp src/store.cpp)
target_link_libraries(knowledge PRIVATE
  knowledge_core PkgConfig::LIBPQ PkgConfig::RABBITMQ Threads::Threads)

enable_testing()
add_executable(test_knowledge tests/test_knowledge.cpp)
target_link_libraries(test_knowledge PRIVATE knowledge_core)
add_test(NAME knowledge COMMAND test_knowledge)

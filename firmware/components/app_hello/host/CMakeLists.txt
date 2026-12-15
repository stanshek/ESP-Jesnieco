cmake_minimum_required(VERSION 3.20)
project(hello_backend LANGUAGES C)

if(NOT ESP_GSP_COMPONENT_DIR AND DEFINED ENV{ESP_GSP_COMPONENT_DIR})
    set(ESP_GSP_COMPONENT_DIR "$ENV{ESP_GSP_COMPONENT_DIR}")
endif()
if(NOT ESP_GSP_COMPONENT_DIR)
    foreach(candidate IN ITEMS
            "${CMAKE_CURRENT_LIST_DIR}/../../../managed_components/espressif__esp-gsp")
        get_filename_component(candidate "${candidate}" ABSOLUTE)
        if(EXISTS "${candidate}/tools/sim_bridge/CMakeLists.txt")
            set(ESP_GSP_COMPONENT_DIR "${candidate}")
            break()
        endif()
    endforeach()
endif()
if(NOT EXISTS "${ESP_GSP_COMPONENT_DIR}/tools/sim_bridge/CMakeLists.txt")
    message(FATAL_ERROR
        "Install espressif/esp-gsp first, or set ESP_GSP_COMPONENT_DIR")
endif()

add_subdirectory("${ESP_GSP_COMPONENT_DIR}/tools/sim_bridge" sim_bridge)
gsp_add_backend(hello_backend
    SOURCES ../app_hello.c ../usage_view.c ../quota_view.c ../team_state.c ../team_view.c
            ../pet_frames.c ../pet_motion.c ../ambient.c platform_pc.c
    INCLUDE_DIRECTORIES ../include ../../app_usage/include
    SCENES ../ui/main.json)
target_compile_definitions(hello_backend PRIVATE JESNIECO_SIM_BRIDGE=1)
set(pet_pack_path "${CMAKE_CURRENT_LIST_DIR}/../pet_data/pet.pack")
set_source_files_properties("../pet_frames.c" PROPERTIES
    OBJECT_DEPENDS "${pet_pack_path}"
    COMPILE_DEFINITIONS "JESNIECO_PET_PACK_PATH=\"${pet_pack_path}\"")

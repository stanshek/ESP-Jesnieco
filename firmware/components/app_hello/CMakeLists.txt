idf_component_register(SRCS "app_hello.c" "usage_view.c" "quota_view.c" "team_state.c" "team_view.c"
    "pet_frames.c" "pet_motion.c" "ambient.c"
    INCLUDE_DIRS "include"
    REQUIRES esp-gsp app_usage
    PRIV_REQUIRES pthread)
set(pet_pack_path "${CMAKE_CURRENT_LIST_DIR}/pet_data/pet.pack")
set_source_files_properties("pet_frames.c" PROPERTIES
    OBJECT_DEPENDS "${pet_pack_path}"
    COMPILE_DEFINITIONS "JESNIECO_PET_PACK_PATH=\"${pet_pack_path}\"")
include("${MOSAICO_UTILS_ROOT}/mosaico-tools/cmake/gsp_bundle.cmake")
mosaico_gsp_add_ui_bundle(${COMPONENT_LIB} "ui/main.json")

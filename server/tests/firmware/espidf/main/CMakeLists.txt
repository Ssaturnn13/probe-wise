idf_component_register(SRCS "main.c" REQUIRES freertos esp_system esp_timer)
target_compile_definitions(${COMPONENT_LIB} PRIVATE SCENARIO=${SCENARIO})
target_compile_options(${COMPONENT_LIB} PRIVATE -Wno-unused-function)

fn main() {
    let debug_info = std::env::var("PROFILE").as_deref() != Ok("release");
    let config = slint_build::CompilerConfiguration::new().with_debug_info(debug_info);
    slint_build::compile_with_config("ui/now-playing.slint", config)
        .expect("compile the PeekBead interface");
}

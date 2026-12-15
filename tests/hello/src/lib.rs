use pyo3::prelude::*;

extern "C" {
    fn hello_add(a: i32, b: i32) -> i32;
}

/// Adds in C, so the test also covers crates that bundle C code.
#[pyfunction]
fn add(a: i32, b: i32) -> i32 {
    unsafe { hello_add(a, b) }
}

#[pymodule]
mod hello {
    #[pymodule_export]
    use super::add;
}

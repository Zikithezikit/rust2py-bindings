use pyo3::prelude::*;

#[pyfunction]
fn add(a: i32, b: i32) -> i32 {
    a + b
}

#[pymodule]
mod hello {
    #[pymodule_export]
    use super::add;
}

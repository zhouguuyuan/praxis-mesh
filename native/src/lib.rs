//! Only ranks candidates and validates embedding values; it owns no memory or visibility state.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyFloat, PyInt, PyList, PyString};
use std::borrow::Cow;
use std::collections::HashMap;

#[pyfunction]
fn fuse<'py>(
    py: Python<'py>,
    channels: Vec<Vec<Bound<'py, PyString>>>,
    k: Bound<'py, PyAny>,
) -> PyResult<Vec<(Bound<'py, PyString>, f64)>> {
    // Ordinary ranks have exactly representable denominators. Use Python integer
    // arithmetic only for inputs that exceed f64's exact integer range.
    let max_len = channels.iter().map(Vec::len).max().unwrap_or(0);
    let small_k = k
        .cast::<PyInt>()
        .ok()
        .and_then(|v| v.extract::<u64>().ok())
        .filter(|v| v.saturating_add(max_len as u64) <= (1 << 53));
    let mut scores = HashMap::with_capacity(max_len);
    for (index, channel) in channels.iter().enumerate() {
        for (offset, item) in channel.iter().enumerate() {
            let key = match item.to_str() {
                Ok(s) => Cow::Borrowed(s.as_bytes()),
                Err(err) if err.is_instance_of::<pyo3::exceptions::PyUnicodeEncodeError>(py) => {
                    let bytes = item.call_method1("encode", ("utf-8", "surrogatepass"))?;
                    Cow::Owned(bytes.cast::<PyBytes>()?.as_bytes().to_vec())
                }
                Err(err) => return Err(err),
            };
            let (_, score, last) = scores.entry(key).or_insert((item, 0.0_f64, None));
            if *last != Some(index) {
                *score += match small_k {
                    Some(base) => 1.0 / ((base + offset as u64 + 1) as f64),
                    None => 1u8
                        .into_pyobject(py)?
                        .div(k.add(offset + 1)?)?
                        .extract::<f64>()?,
                };
                *last = Some(index);
            }
        }
    }
    let mut ranked: Vec<_> = scores.into_iter().collect();
    ranked.sort_unstable_by(|(a, (_, x, _)), (b, (_, y, _))| y.total_cmp(x).then_with(|| a.cmp(b)));
    Ok(ranked
        .into_iter()
        .map(|(_, (item, score, _))| (item.clone(), score))
        .collect())
}

#[pyfunction]
fn vectors(value: &Bound<'_, PyAny>, count: isize, dimension: isize) -> PyResult<Vec<Vec<f64>>> {
    let rows = value
        .cast::<PyList>()
        .ok()
        .filter(|v| v.len() as isize == count)
        .ok_or_else(|| PyValueError::new_err("Embedding result count differs from input"))?;
    let mut output = Vec::with_capacity(rows.len());
    for row in rows {
        let items = row
            .cast::<PyList>()
            .ok()
            .filter(|v| v.len() as isize == dimension)
            .ok_or_else(|| PyValueError::new_err("Embedding dimensions mismatched"))?;
        let mut values = Vec::with_capacity(items.len());
        let mut nonzero = false;
        for item in items {
            if !(item.is_instance_of::<PyFloat>()
                || (item.is_instance_of::<PyInt>() && !item.is_instance_of::<PyBool>()))
            {
                return Err(PyValueError::new_err(
                    "Embedding values must be finite numbers",
                ));
            }
            let number = item.extract::<f64>()?;
            if !number.is_finite() {
                return Err(PyValueError::new_err(
                    "Embedding values must be finite numbers",
                ));
            }
            nonzero |= number != 0.0;
            values.push(number);
        }
        if !nonzero {
            return Err(PyValueError::new_err(
                "Zero vectors cannot support cosine retrieval",
            ));
        }
        output.push(values);
    }
    Ok(output)
}

#[pymodule]
fn _praxismesh_context_kernel(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(vectors, m)?)?;
    m.add_function(wrap_pyfunction!(fuse, m)?)
}

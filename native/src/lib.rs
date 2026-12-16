//! 只处理候选排名与数值，不持有记忆、索引或可见性状态。
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyFloat, PyInt, PyList, PyString};
use std::collections::HashMap;

#[pyfunction]
fn fuse<'py>(
    channels: Vec<Vec<Bound<'py, PyString>>>,
    k: u64,
) -> PyResult<Vec<(Bound<'py, PyString>, f64)>> {
    let mut scores = HashMap::with_capacity(channels.iter().map(Vec::len).max().unwrap_or(0));
    for (index, channel) in channels.iter().enumerate() {
        for (offset, item) in channel.iter().enumerate() {
            // 保留重复项占据的原名次，但同一通道只累加首次出现的分数。
            let (_, score, last) = scores
                .entry(item.to_str()?)
                .or_insert((item, 0.0_f64, None));
            if *last != Some(index) {
                *score += 1.0 / ((k + offset as u64 + 1) as f64);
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
        .ok_or_else(|| PyValueError::new_err("Embedding 返回条数与输入不一致"))?;
    let mut output = Vec::with_capacity(rows.len());
    for row in rows {
        let items = row
            .cast::<PyList>()
            .ok()
            .filter(|v| v.len() as isize == dimension)
            .ok_or_else(|| PyValueError::new_err("Embedding 维度不匹配"))?;
        let mut values = Vec::with_capacity(items.len());
        let mut nonzero = false;
        for item in items {
            if !(item.is_instance_of::<PyFloat>()
                || (item.is_instance_of::<PyInt>() && !item.is_instance_of::<PyBool>()))
            {
                return Err(PyValueError::new_err("Embedding 必须是有限数值"));
            }
            let number = item.extract::<f64>()?;
            if !number.is_finite() {
                return Err(PyValueError::new_err("Embedding 必须是有限数值"));
            }
            nonzero |= number != 0.0;
            values.push(number);
        }
        if !nonzero {
            return Err(PyValueError::new_err("零向量无法用于 cosine 检索"));
        }
        output.push(values);
    }
    Ok(output)
}

#[pymodule]
fn praxismesh_context_kernel(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(vectors, m)?)?;
    m.add_function(wrap_pyfunction!(fuse, m)?)
}

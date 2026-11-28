/* Fast CPython decoder for P1M-E binary memory-access and alias-write rows. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>

static const char HEX_DIGITS[] = "0123456789ABCDEF";

static PyObject *make_hex32(uint32_t value) {
    char buf[10];
    buf[0] = '0';
    buf[1] = 'x';
    for (int i = 0; i < 8; i++) {
        buf[2 + i] = HEX_DIGITS[(value >> (28 - 4 * i)) & 15u];
    }
    return PyUnicode_FromStringAndSize(buf, 10);
}

#define HEX_CACHE_SIZE 4096u
#define HEX_CACHE_MASK (HEX_CACHE_SIZE - 1u)

typedef struct {
    uint32_t key;
    uint8_t valid;
    PyObject *val;
} HexSlot;

static inline PyObject *get_hex32(HexSlot *cache, uint32_t value) {
    uint32_t h = (value * 2654435761u) >> 20;
    HexSlot *slot = &cache[h & HEX_CACHE_MASK];
    if (slot->valid && slot->key == value) {
        Py_INCREF(slot->val);
        return slot->val;
    }
    PyObject *obj = make_hex32(value);
    if (!obj) return NULL;
    Py_XDECREF(slot->val);
    slot->key = value;
    slot->valid = 1;
    slot->val = obj;
    Py_INCREF(obj);
    return obj;
}

static void free_hex_cache(HexSlot *cache) {
    if (!cache) return;
    for (unsigned i = 0; i < HEX_CACHE_SIZE; i++) {
        Py_XDECREF(cache[i].val);
    }
    PyMem_Free(cache);
}

static inline uint32_t rd_u32_le(const uint8_t *p) {
    uint32_t v;
    memcpy(&v, p, sizeof v);
    return v;
}

static inline uint64_t rd_u64_le(const uint8_t *p) {
    uint64_t v;
    memcpy(&v, p, sizeof v);
    return v;
}

static PyObject *decode_mem(PyObject *self, PyObject *args) {
    (void)self;
    Py_buffer buf;
    PyObject *layouts_obj = NULL;
    if (!PyArg_ParseTuple(args, "y*O!", &buf, &PyList_Type, &layouts_obj)) {
        return NULL;
    }
    if ((buf.len % 16) != 0) {
        PyBuffer_Release(&buf);
        PyErr_SetString(PyExc_ValueError, "binary memory rows length is not a multiple of 16");
        return NULL;
    }
    Py_ssize_t count = buf.len / 16;
    Py_ssize_t nlay = PyList_GET_SIZE(layouts_obj);

    PyObject *k_kind = PyUnicode_InternFromString("kind");
    PyObject *k_pc = PyUnicode_InternFromString("pc");
    PyObject *k_inst = PyUnicode_InternFromString("instruction");
    PyObject *k_addr = PyUnicode_InternFromString("address");
    PyObject *k_size = PyUnicode_InternFromString("size");
    PyObject *k_ev = PyUnicode_InternFromString("evidence");
    PyObject *k_init = PyUnicode_InternFromString("initiator");
    PyObject **templates = NULL;
    HexSlot *cache = NULL;
    PyObject *out = NULL;

    if (!k_kind || !k_pc || !k_inst || !k_addr || !k_size || !k_ev || !k_init) {
        goto fail;
    }

    if (nlay > 0) {
        templates = PyMem_Calloc((size_t)nlay, sizeof(PyObject *));
        if (!templates) {
            PyErr_NoMemory();
            goto fail;
        }
        for (Py_ssize_t i = 0; i < nlay; i++) {
            PyObject *tup = PyList_GET_ITEM(layouts_obj, i);
            if (!PyTuple_Check(tup) || PyTuple_GET_SIZE(tup) != 4) {
                PyErr_SetString(PyExc_TypeError, "layout entry must be a 4-tuple");
                goto fail;
            }
            PyObject *d = _PyDict_NewPresized(7);
            if (!d) goto fail;
            templates[i] = d;
            if (PyDict_SetItem(d, k_kind, PyTuple_GET_ITEM(tup, 0)) < 0 ||
                PyDict_SetItem(d, k_pc, Py_None) < 0 ||
                PyDict_SetItem(d, k_inst, Py_None) < 0 ||
                PyDict_SetItem(d, k_addr, Py_None) < 0 ||
                PyDict_SetItem(d, k_size, PyTuple_GET_ITEM(tup, 1)) < 0 ||
                PyDict_SetItem(d, k_ev, PyTuple_GET_ITEM(tup, 2)) < 0) {
                goto fail;
            }
            PyObject *init = PyTuple_GET_ITEM(tup, 3);
            if (init != Py_None && PyDict_SetItem(d, k_init, init) < 0) {
                goto fail;
            }
        }
    }

    cache = PyMem_Calloc(HEX_CACHE_SIZE, sizeof(HexSlot));
    if (!cache) {
        PyErr_NoMemory();
        goto fail;
    }

    out = PyList_New(count);
    if (!out) goto fail;

    const uint8_t *p = (const uint8_t *)buf.buf;
    for (Py_ssize_t i = 0; i < count; i++, p += 16) {
        uint64_t w0 = rd_u64_le(p);
        uint64_t w1 = rd_u64_le(p + 8);
        uint32_t pc = (uint32_t)w0;
        uint32_t addr = (uint32_t)(w0 >> 32);
        uint64_t tick = w1 & UINT64_C(0x0000FFFFFFFFFFFF);
        Py_ssize_t lid = (Py_ssize_t)(w1 >> 48);
        if (lid >= nlay) {
            PyErr_Format(PyExc_ValueError, "binary memory row layout id %zd out of range %zd", lid, nlay);
            goto fail;
        }
        PyObject *d = PyDict_Copy(templates[lid]);
        if (!d) goto fail;
        PyObject *pcs = get_hex32(cache, pc);
        PyObject *addrs = pcs ? get_hex32(cache, addr) : NULL;
        PyObject *ticko = addrs ? PyLong_FromUnsignedLongLong(tick) : NULL;
        if (!ticko ||
            PyDict_SetItem(d, k_pc, pcs) < 0 ||
            PyDict_SetItem(d, k_inst, ticko) < 0 ||
            PyDict_SetItem(d, k_addr, addrs) < 0) {
            Py_XDECREF(pcs);
            Py_XDECREF(addrs);
            Py_XDECREF(ticko);
            Py_DECREF(d);
            goto fail;
        }
        Py_DECREF(pcs);
        Py_DECREF(addrs);
        Py_DECREF(ticko);
        PyList_SET_ITEM(out, i, d);
    }

    goto cleanup;

fail:
    Py_CLEAR(out);

cleanup:
    free_hex_cache(cache);
    if (templates) {
        for (Py_ssize_t i = 0; i < nlay; i++) {
            Py_XDECREF(templates[i]);
        }
        PyMem_Free(templates);
    }
    Py_XDECREF(k_kind);
    Py_XDECREF(k_pc);
    Py_XDECREF(k_inst);
    Py_XDECREF(k_addr);
    Py_XDECREF(k_size);
    Py_XDECREF(k_ev);
    Py_XDECREF(k_init);
    PyBuffer_Release(&buf);
    return out;
}

static PyObject *decode_alias(PyObject *self, PyObject *args) {
    (void)self;
    Py_buffer buf;
    if (!PyArg_ParseTuple(args, "y*", &buf)) {
        return NULL;
    }
    if ((buf.len % 12) != 0) {
        PyBuffer_Release(&buf);
        PyErr_SetString(PyExc_ValueError, "binary alias rows length is not a multiple of 12");
        return NULL;
    }
    Py_ssize_t count = buf.len / 12;

    PyObject *k_kind = PyUnicode_InternFromString("kind");
    PyObject *k_from = PyUnicode_InternFromString("from");
    PyObject *k_to = PyUnicode_InternFromString("to");
    PyObject *k_size = PyUnicode_InternFromString("size");
    PyObject *v_alias = PyUnicode_InternFromString("alias-write");
    PyObject *tmpl = NULL;
    HexSlot *cache = NULL;
    PyObject *out = NULL;

    if (!k_kind || !k_from || !k_to || !k_size || !v_alias) {
        goto fail;
    }
    tmpl = _PyDict_NewPresized(4);
    if (!tmpl ||
        PyDict_SetItem(tmpl, k_kind, v_alias) < 0 ||
        PyDict_SetItem(tmpl, k_from, Py_None) < 0 ||
        PyDict_SetItem(tmpl, k_to, Py_None) < 0 ||
        PyDict_SetItem(tmpl, k_size, Py_None) < 0) {
        goto fail;
    }

    cache = PyMem_Calloc(HEX_CACHE_SIZE, sizeof(HexSlot));
    if (!cache) {
        PyErr_NoMemory();
        goto fail;
    }

    out = PyList_New(count);
    if (!out) goto fail;

    const uint8_t *p = (const uint8_t *)buf.buf;
    for (Py_ssize_t i = 0; i < count; i++, p += 12) {
        uint32_t from = rd_u32_le(p);
        uint32_t to = rd_u32_le(p + 4);
        uint32_t size = rd_u32_le(p + 8);
        PyObject *d = PyDict_Copy(tmpl);
        if (!d) goto fail;
        PyObject *froms = get_hex32(cache, from);
        PyObject *tos = froms ? get_hex32(cache, to) : NULL;
        PyObject *szo = tos ? PyLong_FromUnsignedLong(size) : NULL;
        if (!szo ||
            PyDict_SetItem(d, k_from, froms) < 0 ||
            PyDict_SetItem(d, k_to, tos) < 0 ||
            PyDict_SetItem(d, k_size, szo) < 0) {
            Py_XDECREF(froms);
            Py_XDECREF(tos);
            Py_XDECREF(szo);
            Py_DECREF(d);
            goto fail;
        }
        Py_DECREF(froms);
        Py_DECREF(tos);
        Py_DECREF(szo);
        PyList_SET_ITEM(out, i, d);
    }

    goto cleanup;

fail:
    Py_CLEAR(out);

cleanup:
    free_hex_cache(cache);
    Py_XDECREF(tmpl);
    Py_XDECREF(k_kind);
    Py_XDECREF(k_from);
    Py_XDECREF(k_to);
    Py_XDECREF(k_size);
    Py_XDECREF(v_alias);
    PyBuffer_Release(&buf);
    return out;
}

static PyMethodDef Methods[] = {
    {"decode_mem", decode_mem, METH_VARARGS, "Decode packed 16-byte P1M-E memory rows."},
    {"decode_alias", decode_alias, METH_VARARGS, "Decode packed 12-byte P1M-E alias-write rows."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module_def = {
    .m_base = PyModuleDef_HEAD_INIT,
    .m_name = "_p1me_binrows",
    .m_doc = "Fast binary row decoder for P1M-E machine reports.",
    .m_size = -1,
    .m_methods = Methods,
};

PyMODINIT_FUNC PyInit__p1me_binrows(void) {
    return PyModule_Create(&module_def);
}

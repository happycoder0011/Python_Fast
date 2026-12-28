/* Passthrough wrapper for PYMEM_DOMAIN_OBJ.
 * It forwards every request to the existing allocator and counts calls.
 * Copy this directory to allocators/<new_name>/ to write another wrapper.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <pthread.h>
#include <stdatomic.h>

static PyMemAllocatorEx previous;
static int installed = 0;
static pthread_mutex_t control = PTHREAD_MUTEX_INITIALIZER;

static atomic_ullong malloc_calls;
static atomic_ullong calloc_calls;
static atomic_ullong realloc_calls;
static atomic_ullong free_calls;

static void *wrap_malloc(void *ctx, size_t size) {
    (void)ctx;
    atomic_fetch_add_explicit(&malloc_calls, 1, memory_order_relaxed);
    return previous.malloc(previous.ctx, size);
}

static void *wrap_calloc(void *ctx, size_t nelem, size_t elsize) {
    (void)ctx;
    atomic_fetch_add_explicit(&calloc_calls, 1, memory_order_relaxed);
    return previous.calloc(previous.ctx, nelem, elsize);
}

static void *wrap_realloc(void *ctx, void *ptr, size_t size) {
    (void)ctx;
    atomic_fetch_add_explicit(&realloc_calls, 1, memory_order_relaxed);
    return previous.realloc(previous.ctx, ptr, size);
}

static void wrap_free(void *ctx, void *ptr) {
    (void)ctx;
    atomic_fetch_add_explicit(&free_calls, 1, memory_order_relaxed);
    previous.free(previous.ctx, ptr);
}

static PyObject *install(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    pthread_mutex_lock(&control);
    if (!installed) {
        PyMem_GetAllocator(PYMEM_DOMAIN_OBJ, &previous);
        PyMemAllocatorEx wrapper = {
            NULL, wrap_malloc, wrap_calloc, wrap_realloc, wrap_free
        };
        PyMem_SetAllocator(PYMEM_DOMAIN_OBJ, &wrapper);
        installed = 1;
    }
    pthread_mutex_unlock(&control);
    Py_RETURN_NONE;
}

static PyObject *uninstall(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    pthread_mutex_lock(&control);
    if (installed) {
        PyMemAllocatorEx current;
        PyMem_GetAllocator(PYMEM_DOMAIN_OBJ, &current);
        if (current.malloc != wrap_malloc) {
            pthread_mutex_unlock(&control);
            PyErr_SetString(PyExc_RuntimeError,
                "Another allocator was installed on top of this wrapper");
            return NULL;
        }
        PyMem_SetAllocator(PYMEM_DOMAIN_OBJ, &previous);
        installed = 0;
    }
    pthread_mutex_unlock(&control);
    Py_RETURN_NONE;
}

static PyObject *stats(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    return Py_BuildValue(
        "{s:K,s:K,s:K,s:K}",
        "malloc_calls", (unsigned long long)atomic_load(&malloc_calls),
        "calloc_calls", (unsigned long long)atomic_load(&calloc_calls),
        "realloc_calls", (unsigned long long)atomic_load(&realloc_calls),
        "free_calls", (unsigned long long)atomic_load(&free_calls));
}

static PyMethodDef methods[] = {
    {"install", install, METH_NOARGS, "Install the wrapper."},
    {"uninstall", uninstall, METH_NOARGS, "Restore the previous allocator."},
    {"stats", stats, METH_NOARGS, "Return cumulative allocator call counts."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "lab_allocator", NULL, -1, methods,
    NULL, NULL, NULL, NULL
};

PyMODINIT_FUNC PyInit_lab_allocator(void) {
    return PyModule_Create(&module);
}

/* Passthrough wrapper for PYMEM_DOMAIN_OBJ and PYMEM_DOMAIN_MEM.
 * Forwards every request to the existing allocator and counts calls + cumulative allocation bytes.
 * Copy this directory to allocators/<new_name>/ to write another wrapper.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <pthread.h>
#include <stdatomic.h>

static PyMemAllocatorEx previous_obj;
static PyMemAllocatorEx previous_mem;
static int installed = 0;
static pthread_mutex_t control = PTHREAD_MUTEX_INITIALIZER;

static atomic_ullong malloc_calls;
static atomic_ullong calloc_calls;
static atomic_ullong realloc_calls;
static atomic_ullong free_calls;
static atomic_ullong obj_bytes_allocated;
static atomic_ullong mem_bytes_allocated;

static void *wrap_obj_malloc(void *ctx, size_t size) {
    (void)ctx;
    atomic_fetch_add_explicit(&malloc_calls, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&obj_bytes_allocated, (unsigned long long)size, memory_order_relaxed);
    return previous_obj.malloc(previous_obj.ctx, size);
}

static void *wrap_obj_calloc(void *ctx, size_t nelem, size_t elsize) {
    (void)ctx;
    atomic_fetch_add_explicit(&calloc_calls, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&obj_bytes_allocated, (unsigned long long)(nelem * elsize), memory_order_relaxed);
    return previous_obj.calloc(previous_obj.ctx, nelem, elsize);
}

static void *wrap_obj_realloc(void *ctx, void *ptr, size_t size) {
    (void)ctx;
    atomic_fetch_add_explicit(&realloc_calls, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&obj_bytes_allocated, (unsigned long long)size, memory_order_relaxed);
    return previous_obj.realloc(previous_obj.ctx, ptr, size);
}

static void wrap_obj_free(void *ctx, void *ptr) {
    (void)ctx;
    atomic_fetch_add_explicit(&free_calls, 1, memory_order_relaxed);
    previous_obj.free(previous_obj.ctx, ptr);
}

static void *wrap_mem_malloc(void *ctx, size_t size) {
    (void)ctx;
    atomic_fetch_add_explicit(&mem_bytes_allocated, (unsigned long long)size, memory_order_relaxed);
    return previous_mem.malloc(previous_mem.ctx, size);
}

static void *wrap_mem_calloc(void *ctx, size_t nelem, size_t elsize) {
    (void)ctx;
    atomic_fetch_add_explicit(&mem_bytes_allocated, (unsigned long long)(nelem * elsize), memory_order_relaxed);
    return previous_mem.calloc(previous_mem.ctx, nelem, elsize);
}

static void *wrap_mem_realloc(void *ctx, void *ptr, size_t size) {
    (void)ctx;
    atomic_fetch_add_explicit(&mem_bytes_allocated, (unsigned long long)size, memory_order_relaxed);
    return previous_mem.realloc(previous_mem.ctx, ptr, size);
}

static void wrap_mem_free(void *ctx, void *ptr) {
    (void)ctx;
    previous_mem.free(previous_mem.ctx, ptr);
}

static PyObject *install(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    pthread_mutex_lock(&control);
    if (!installed) {
        PyMem_GetAllocator(PYMEM_DOMAIN_OBJ, &previous_obj);
        PyMem_GetAllocator(PYMEM_DOMAIN_MEM, &previous_mem);
        PyMemAllocatorEx obj_wrapper = {
            NULL, wrap_obj_malloc, wrap_obj_calloc, wrap_obj_realloc, wrap_obj_free
        };
        PyMemAllocatorEx mem_wrapper = {
            NULL, wrap_mem_malloc, wrap_mem_calloc, wrap_mem_realloc, wrap_mem_free
        };
        PyMem_SetAllocator(PYMEM_DOMAIN_OBJ, &obj_wrapper);
        PyMem_SetAllocator(PYMEM_DOMAIN_MEM, &mem_wrapper);
        installed = 1;
    }
    pthread_mutex_unlock(&control);
    Py_RETURN_NONE;
}

static PyObject *uninstall(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    pthread_mutex_lock(&control);
    if (installed) {
        PyMemAllocatorEx current_obj, current_mem;
        PyMem_GetAllocator(PYMEM_DOMAIN_OBJ, &current_obj);
        PyMem_GetAllocator(PYMEM_DOMAIN_MEM, &current_mem);
        if (current_obj.malloc != wrap_obj_malloc || current_mem.malloc != wrap_mem_malloc) {
            pthread_mutex_unlock(&control);
            PyErr_SetString(PyExc_RuntimeError,
                "Another allocator was installed on top of this wrapper");
            return NULL;
        }
        PyMem_SetAllocator(PYMEM_DOMAIN_OBJ, &previous_obj);
        PyMem_SetAllocator(PYMEM_DOMAIN_MEM, &previous_mem);
        installed = 0;
    }
    pthread_mutex_unlock(&control);
    Py_RETURN_NONE;
}

static PyObject *stats(PyObject *self, PyObject *unused) {
    (void)self; (void)unused;
    unsigned long long ob = (unsigned long long)atomic_load(&obj_bytes_allocated);
    unsigned long long mb = (unsigned long long)atomic_load(&mem_bytes_allocated);
    return Py_BuildValue(
        "{s:K,s:K,s:K,s:K,s:K,s:K,s:K}",
        "malloc_calls", (unsigned long long)atomic_load(&malloc_calls),
        "calloc_calls", (unsigned long long)atomic_load(&calloc_calls),
        "realloc_calls", (unsigned long long)atomic_load(&realloc_calls),
        "free_calls", (unsigned long long)atomic_load(&free_calls),
        "obj_bytes_allocated", ob,
        "mem_bytes_allocated", mb,
        "bytes_allocated", ob + mb);
}

static PyMethodDef methods[] = {
    {"install", install, METH_NOARGS, "Install the wrapper."},
    {"uninstall", uninstall, METH_NOARGS, "Restore the previous allocator."},
    {"stats", stats, METH_NOARGS, "Return cumulative allocator call counts and bytes."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "lab_allocator", NULL, -1, methods,
    NULL, NULL, NULL, NULL
};

PyMODINIT_FUNC PyInit_lab_allocator(void) {
    return PyModule_Create(&module);
}

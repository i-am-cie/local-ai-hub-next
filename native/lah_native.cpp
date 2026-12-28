// Local AI Hub native core extension (Python C API, C++17, no third-party deps).
//
// Provides the same three entry points as local_ai_hub.native_core:
//   * sha256_file(path) -> str
//   * sha256_files(paths, threads=0) -> list[str | None]
//   * verify_manifest_files(root, raw_rels, expected_hashes, threads=0) -> list[str]
//
// Implementation notes:
//   * Custom scalar FIPS 180-4 SHA-256 (no OpenSSL / Windows CNG dependency).
//   * CreateFileW / ReadFile with wide (UTF-16) paths, so Chinese characters,
//     spaces and long paths work.
//   * Batch work is dispatched across std::thread workers; the GIL is released
//     for the whole parallel phase. Per-file digesting also releases the GIL.
//   * Directory traversal protection mirrors the Python security layer:
//     resolved final paths must stay under the resolved bundle root. A path
//     that cannot be resolved safely is rejected conservatively.

#include <Python.h>

#include <windows.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

namespace lah_native {

// ---------------------------------------------------------------------------
// SHA-256 (FIPS 180-4), scalar reference implementation
// ---------------------------------------------------------------------------

constexpr uint32_t K[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
    0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
    0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
    0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
    0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

inline uint32_t rotr(uint32_t x, int n) noexcept {
    return (x >> n) | (x << (32 - n));
}

inline uint32_t ch(uint32_t x, uint32_t y, uint32_t z) noexcept {
    return (x & y) ^ (~x & z);
}

inline uint32_t maj(uint32_t x, uint32_t y, uint32_t z) noexcept {
    return (x & y) ^ (x & z) ^ (y & z);
}

inline uint32_t big_sigma0(uint32_t x) noexcept {
    return rotr(x, 2) ^ rotr(x, 13) ^ rotr(x, 22);
}

inline uint32_t big_sigma1(uint32_t x) noexcept {
    return rotr(x, 6) ^ rotr(x, 11) ^ rotr(x, 25);
}

inline uint32_t small_sigma0(uint32_t x) noexcept {
    return rotr(x, 7) ^ rotr(x, 18) ^ (x >> 3);
}

inline uint32_t small_sigma1(uint32_t x) noexcept {
    return rotr(x, 17) ^ rotr(x, 19) ^ (x >> 10);
}

class Sha256 {
public:
    Sha256() noexcept { reset(); }

    void reset() noexcept {
        h_[0] = 0x6a09e667;
        h_[1] = 0xbb67ae85;
        h_[2] = 0x3c6ef372;
        h_[3] = 0xa54ff53a;
        h_[4] = 0x510e527f;
        h_[5] = 0x9b05688c;
        h_[6] = 0x1f83d9ab;
        h_[7] = 0x5be0cd19;
        buf_len_ = 0;
        total_bytes_ = 0;
    }

    void update(const uint8_t* data, size_t len) noexcept {
        total_bytes_ += static_cast<uint64_t>(len);
        while (len > 0) {
            const size_t take = std::min(64 - buf_len_, len);
            std::memcpy(buf_ + buf_len_, data, take);
            buf_len_ += take;
            data += take;
            len -= take;
            if (buf_len_ == 64) {
                compress(buf_);
                buf_len_ = 0;
            }
        }
    }

    void finalize(uint8_t out[32]) noexcept {
        const uint64_t bit_len = total_bytes_ * 8;
        uint8_t pad = 0x80;
        update(&pad, 1);
        uint8_t zero = 0;
        while (buf_len_ != 56) {
            update(&zero, 1);
        }
        uint8_t len_bytes[8];
        uint64_t bits = bit_len;
        for (int i = 7; i >= 0; --i) {
            len_bytes[i] = static_cast<uint8_t>(bits & 0xff);
            bits >>= 8;
        }
        update(len_bytes, 8);
        for (int i = 0; i < 8; ++i) {
            out[i * 4] = static_cast<uint8_t>((h_[i] >> 24) & 0xff);
            out[i * 4 + 1] = static_cast<uint8_t>((h_[i] >> 16) & 0xff);
            out[i * 4 + 2] = static_cast<uint8_t>((h_[i] >> 8) & 0xff);
            out[i * 4 + 3] = static_cast<uint8_t>(h_[i] & 0xff);
        }
    }

private:
    void compress(const uint8_t block[64]) noexcept {
        uint32_t w[64];
        for (int i = 0; i < 16; ++i) {
            w[i] = (static_cast<uint32_t>(block[i * 4]) << 24) |
                   (static_cast<uint32_t>(block[i * 4 + 1]) << 16) |
                   (static_cast<uint32_t>(block[i * 4 + 2]) << 8) |
                   static_cast<uint32_t>(block[i * 4 + 3]);
        }
        for (int i = 16; i < 64; ++i) {
            w[i] = small_sigma1(w[i - 2]) + w[i - 7] + small_sigma0(w[i - 15]) + w[i - 16];
        }

        uint32_t a = h_[0], b = h_[1], c = h_[2], d = h_[3];
        uint32_t e = h_[4], f = h_[5], g = h_[6], hh = h_[7];

        for (int i = 0; i < 64; ++i) {
            const uint32_t t1 = hh + big_sigma1(e) + ch(e, f, g) + K[i] + w[i];
            const uint32_t t2 = big_sigma0(a) + maj(a, b, c);
            hh = g;
            g = f;
            f = e;
            e = d + t1;
            d = c;
            c = b;
            b = a;
            a = t1 + t2;
        }

        h_[0] += a;
        h_[1] += b;
        h_[2] += c;
        h_[3] += d;
        h_[4] += e;
        h_[5] += f;
        h_[6] += g;
        h_[7] += hh;
    }

    uint32_t h_[8];
    uint8_t buf_[64];
    size_t buf_len_;
    uint64_t total_bytes_;
};

// ---------------------------------------------------------------------------
// Path helpers (UTF-16)
// ---------------------------------------------------------------------------

std::wstring strip_ws(const std::wstring& s) {
    size_t start = 0;
    while (start < s.size() && iswspace(static_cast<wint_t>(s[start]))) {
        ++start;
    }
    size_t end = s.size();
    while (end > start && iswspace(static_cast<wint_t>(s[end - 1]))) {
        --end;
    }
    return s.substr(start, end - start);
}

bool starts_with(const std::wstring& s, const wchar_t* prefix) {
    const size_t n = std::wcslen(prefix);
    return s.size() >= n && s.compare(0, n, prefix) == 0;
}

std::wstring with_long_path_prefix(const std::wstring& p) {
    if (starts_with(p, L"\\\\?\\") || starts_with(p, L"\\\\.\\")) {
        return p;
    }
    if (starts_with(p, L"\\\\")) {
        return p;
    }
    if (p.size() >= 2 && iswalpha(static_cast<wint_t>(p[0])) && p[1] == L':') {
        return L"\\\\?\\" + p;
    }
    // Relative paths stay as-is so CreateFileW resolves them against the CWD.
    return p;
}

std::wstring normalize_path_prefix(std::wstring s) {
    if (starts_with(s, L"\\\\?\\") || starts_with(s, L"\\\\.\\")) {
        s.erase(0, 4);
    }
    for (auto& c : s) {
        c = static_cast<wchar_t>(towlower(static_cast<wint_t>(c)));
    }
    return s;
}

// Validate a manifest relative path against the Python rules. On success,
// ``out_rel`` receives the normalized POSIX-style relative path (forward slashes).
bool normalize_rel(const std::wstring& raw_in, std::wstring& out_rel) {
    std::wstring s = strip_ws(raw_in);
    for (auto& c : s) {
        if (c == L'\\') {
            c = L'/';
        }
    }
    if (s.empty() || s[0] == L'/' || s.find(L':') != std::wstring::npos) {
        return false;
    }
    std::vector<std::wstring> parts;
    size_t pos = 0;
    while (pos <= s.size()) {
        size_t next = s.find(L'/', pos);
        std::wstring part = (next == std::wstring::npos) ? s.substr(pos) : s.substr(pos, next - pos);
        if (part != L"" && part != L".") {
            parts.push_back(part);
        }
        if (next == std::wstring::npos) {
            break;
        }
        pos = next + 1;
    }
    if (parts.empty()) {
        return false;
    }
    for (const auto& part : parts) {
        if (part == L"..") {
            return false;
        }
    }
    out_rel.clear();
    for (size_t i = 0; i < parts.size(); ++i) {
        if (i > 0) {
            out_rel.push_back(L'/');
        }
        out_rel += parts[i];
    }
    return true;
}

std::wstring rel_to_win(const std::wstring& rel_posix) {
    std::wstring out = rel_posix;
    for (auto& c : out) {
        if (c == L'/') {
            c = L'\\';
        }
    }
    return out;
}

// Resolve a directory to its final path via a handle (follows junctions/symlinks).
std::wstring final_path_for_dir(const std::wstring& root) {
    HANDLE handle = CreateFileW(
        with_long_path_prefix(root).c_str(), GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
        OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        return root;
    }
    wchar_t buffer[4096];
    const DWORD written = GetFinalPathNameByHandleW(handle, buffer, 4096, 0);
    CloseHandle(handle);
    if (written == 0 || written >= 4096) {
        return root;
    }
    return std::wstring(buffer, written);
}

std::wstring final_path_for_file(HANDLE handle) {
    wchar_t buffer[4096];
    const DWORD written = GetFinalPathNameByHandleW(handle, buffer, 4096, 0);
    if (written == 0 || written >= 4096) {
        return L"";
    }
    return std::wstring(buffer, written);
}

bool under_root(const std::wstring& root_final, const std::wstring& candidate_final) {
    const std::wstring a = normalize_path_prefix(root_final);
    const std::wstring b = normalize_path_prefix(candidate_final);
    if (a.empty() || b.empty()) {
        return false;
    }
    if (a == b) {
        return true;
    }
    if (b.size() > a.size() && b[a.size()] == L'\\' && b.compare(0, a.size(), a) == 0) {
        return true;
    }
    return false;
}

// ---------------------------------------------------------------------------
// Hashing
// ---------------------------------------------------------------------------

constexpr size_t kReadBuffer = 1024 * 1024;

bool hash_file(const std::wstring& path, std::string& digest_hex);
bool hash_opened_handle(HANDLE handle, std::string& digest_hex);

std::string digest_to_hex(const uint8_t out[32]) {
    static const char hex[] = "0123456789abcdef";
    std::string digest(64, '0');
    for (int i = 0; i < 32; ++i) {
        digest[i * 2] = hex[(out[i] >> 4) & 0x0f];
        digest[i * 2 + 1] = hex[out[i] & 0x0f];
    }
    return digest;
}

bool hash_file(const std::wstring& path, std::string& digest_hex) {
    HANDLE handle = CreateFileW(
        with_long_path_prefix(path).c_str(), GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
        OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        return false;
    }
    const bool ok = hash_opened_handle(handle, digest_hex);
    CloseHandle(handle);
    return ok;
}

bool hash_opened_handle(HANDLE handle, std::string& digest_hex) {
    if (SetFilePointer(handle, 0, nullptr, FILE_BEGIN) == INVALID_SET_FILE_POINTER) {
        return false;
    }
    Sha256 sha;
    std::vector<uint8_t> buffer(kReadBuffer);
    while (true) {
        DWORD read = 0;
        if (!ReadFile(handle, buffer.data(), static_cast<DWORD>(buffer.size()), &read, nullptr)) {
            return false;
        }
        if (read == 0) {
            break;
        }
        sha.update(buffer.data(), read);
    }
    uint8_t out[32];
    sha.finalize(out);
    digest_hex = digest_to_hex(out);
    return true;
}

int resolve_threads(int requested) {
    if (requested > 0) {
        return std::min(requested, 64);
    }
    const unsigned hw = std::thread::hardware_concurrency();
    int n = hw != 0 ? static_cast<int>(hw) : 4;
    if (n > 8) {
        n = 8;
    }
    return std::max(1, n);
}

// ---------------------------------------------------------------------------
// verify_manifest_files
// ---------------------------------------------------------------------------

enum class VerifyStatus { Ok, InvalidPath, Missing, Unreadable, Modified };

struct VerifyJob {
    std::wstring root;
    std::wstring raw;
    std::wstring rel;
    std::string expected;
};

struct VerifyResult {
    VerifyStatus status;
};

VerifyResult run_verify_job(const VerifyJob& job, const std::wstring& root_final) {
    std::wstring root_win = job.root;
    for (auto& c : root_win) {
        if (c == L'/') {
            c = L'\\';
        }
    }
    const std::wstring candidate_rel = rel_to_win(job.rel);
    std::wstring candidate_path;
    if (!root_win.empty() && root_win.back() == L'\\') {
        candidate_path = root_win + candidate_rel;
    } else {
        candidate_path = root_win + L"\\" + candidate_rel;
    }

    const DWORD attrs = GetFileAttributesW(with_long_path_prefix(candidate_path).c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES) {
        return {VerifyStatus::Missing};
    }
    if ((attrs & FILE_ATTRIBUTE_DIRECTORY) || (attrs & FILE_ATTRIBUTE_REPARSE_POINT)) {
        // Directories and reparse points (junctions/symlinks to directories) are
        // resolved before reporting: an entry escaping root must be flagged
        // invalid_path (matching the Python _safe_join semantics), while an
        // in-root directory is simply "missing" because it is not a file.
        HANDLE dir_handle = CreateFileW(
            with_long_path_prefix(candidate_path).c_str(), GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
            OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, nullptr);
        if (dir_handle == INVALID_HANDLE_VALUE) {
            return {VerifyStatus::Missing};
        }
        const std::wstring dir_final = final_path_for_file(dir_handle);
        CloseHandle(dir_handle);
        if (!dir_final.empty() && !under_root(root_final, dir_final)) {
            return {VerifyStatus::InvalidPath};
        }
        return {VerifyStatus::Missing};
    }

    HANDLE handle = CreateFileW(
        with_long_path_prefix(candidate_path).c_str(), GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
        OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        return {VerifyStatus::Unreadable};
    }

    // Traversal / reparse point check: the final resolved path must stay under
    // the resolved bundle root. If resolution cannot be verified, fail closed.
    const std::wstring candidate_final = final_path_for_file(handle);
    if (!under_root(root_final, candidate_final)) {
        CloseHandle(handle);
        return {VerifyStatus::InvalidPath};
    }

    std::string digest;
    const bool hashed = hash_opened_handle(handle, digest);
    CloseHandle(handle);
    if (!hashed) {
        return {VerifyStatus::Unreadable};
    }

    if (digest != job.expected) {
        return {VerifyStatus::Modified};
    }
    return {VerifyStatus::Ok};
}

// ---------------------------------------------------------------------------
// Python argument helpers
// ---------------------------------------------------------------------------

bool pyobj_to_wstring(PyObject* obj, std::wstring& out) {
    if (PyUnicode_Check(obj)) {
        Py_ssize_t len = 0;
        wchar_t* wide = PyUnicode_AsWideCharString(obj, &len);
        if (wide == nullptr) {
            return false;
        }
        out.assign(wide, static_cast<size_t>(len));
        PyMem_Free(wide);
        return true;
    }
    PyErr_SetString(PyExc_TypeError, "path must be a string");
    return false;
}

std::string wstring_to_utf8(const std::wstring& value) {
    PyObject* unicode = PyUnicode_FromWideChar(value.c_str(), static_cast<Py_ssize_t>(value.size()));
    if (unicode == nullptr) {
        return "";
    }
    const char* chars = PyUnicode_AsUTF8(unicode);
    std::string out = chars != nullptr ? chars : "";
    Py_DECREF(unicode);
    return out;
}

std::string normalize_expected(PyObject* obj) {
    if (obj == nullptr || obj == Py_None) {
        return "";
    }
    PyObject* str = PyObject_Str(obj);
    if (str == nullptr) {
        PyErr_Clear();
        return "";
    }
    const char* chars = PyUnicode_AsUTF8(str);
    std::string value = chars != nullptr ? chars : "";
    Py_DECREF(str);
    size_t start = 0;
    while (start < value.size() && isspace(static_cast<unsigned char>(value[start]))) {
        ++start;
    }
    size_t end = value.size();
    while (end > start && isspace(static_cast<unsigned char>(value[end - 1]))) {
        --end;
    }
    value = value.substr(start, end - start);
    for (auto& c : value) {
        c = static_cast<char>(tolower(static_cast<unsigned char>(c)));
    }
    return value;
}

// ---------------------------------------------------------------------------
// Module entry points
// ---------------------------------------------------------------------------

PyObject* py_sha256_file(PyObject*, PyObject* args) {
    PyObject* path_obj;
    if (!PyArg_ParseTuple(args, "U:sha256_file", &path_obj)) {
        return nullptr;
    }
    std::wstring path;
    if (!pyobj_to_wstring(path_obj, path)) {
        return nullptr;
    }

    std::string digest;
    bool ok = false;
    Py_BEGIN_ALLOW_THREADS
    ok = hash_file(path, digest);
    Py_END_ALLOW_THREADS

    if (!ok) {
        PyErr_SetString(PyExc_OSError, "cannot read file for sha256");
        return nullptr;
    }
    return PyUnicode_FromString(digest.c_str());
}

PyObject* py_sha256_files(PyObject*, PyObject* args, PyObject* kwargs) {
    PyObject* paths_obj;
    int threads = 0;
    static char* kwlist[] = {"paths", "threads", nullptr};
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "O|i:sha256_files", kwlist, &paths_obj, &threads)) {
        return nullptr;
    }

    PyObject* iterator = PyObject_GetIter(paths_obj);
    if (iterator == nullptr) {
        return nullptr;
    }
    std::vector<std::wstring> paths;
    while (true) {
        PyObject* item = PyIter_Next(iterator);
        if (item == nullptr) {
            break;
        }
        std::wstring path;
        if (!pyobj_to_wstring(item, path)) {
            Py_DECREF(item);
            Py_DECREF(iterator);
            return nullptr;
        }
        paths.push_back(std::move(path));
        Py_DECREF(item);
    }
    Py_DECREF(iterator);

    const int n_threads = resolve_threads(threads);
    struct HashResult {
        std::string digest;
        bool ok = false;
    };
    std::vector<HashResult> results(paths.size());

    {
        Py_BEGIN_ALLOW_THREADS
        std::atomic<size_t> next{0};
        auto worker = [&]() {
            while (true) {
                const size_t i = next.fetch_add(1);
                if (i >= paths.size()) {
                    break;
                }
                std::string digest;
                results[i].ok = hash_file(paths[i], digest);
                results[i].digest = std::move(digest);
            }
        };
        std::vector<std::thread> pool;
        const size_t n = std::min<size_t>(static_cast<size_t>(n_threads), paths.size());
        pool.reserve(n);
        for (size_t i = 0; i < n; ++i) {
            pool.emplace_back(worker);
        }
        for (auto& t : pool) {
            t.join();
        }
        Py_END_ALLOW_THREADS
    }

    PyObject* out = PyList_New(static_cast<Py_ssize_t>(results.size()));
    if (out == nullptr) {
        return nullptr;
    }
    for (size_t i = 0; i < results.size(); ++i) {
        PyObject* value;
        if (results[i].ok) {
            value = PyUnicode_FromString(results[i].digest.c_str());
        } else {
            Py_INCREF(Py_None);
            value = Py_None;
        }
        if (value == nullptr) {
            Py_DECREF(out);
            return nullptr;
        }
        PyList_SET_ITEM(out, static_cast<Py_ssize_t>(i), value);
    }
    return out;
}

PyObject* py_verify_manifest_files(PyObject*, PyObject* args, PyObject* kwargs) {
    PyObject* root_obj;
    PyObject* rels_obj;
    PyObject* expected_obj;
    int threads = 0;
    static char* kwlist[] = {"root", "raw_rels", "expected_hashes", "threads", nullptr};
    if (!PyArg_ParseTupleAndKeywords(
            args, kwargs, "UOO|i:verify_manifest_files", kwlist, &root_obj, &rels_obj,
            &expected_obj, &threads)) {
        return nullptr;
    }

    std::wstring root;
    if (!pyobj_to_wstring(root_obj, root)) {
        return nullptr;
    }

    PyObject* rel_iter = PyObject_GetIter(rels_obj);
    if (rel_iter == nullptr) {
        return nullptr;
    }
    std::vector<VerifyJob> jobs;
    while (true) {
        PyObject* item = PyIter_Next(rel_iter);
        if (item == nullptr) {
            break;
        }
        std::wstring raw;
        if (!pyobj_to_wstring(item, raw)) {
            Py_DECREF(item);
            Py_DECREF(rel_iter);
            return nullptr;
        }
        VerifyJob job;
        job.root = root;
        job.raw = std::move(raw);
        jobs.push_back(std::move(job));
        Py_DECREF(item);
    }
    Py_DECREF(rel_iter);

    std::vector<std::string> expected;
    PyObject* exp_iter = PyObject_GetIter(expected_obj);
    if (exp_iter == nullptr) {
        return nullptr;
    }
    while (true) {
        PyObject* item = PyIter_Next(exp_iter);
        if (item == nullptr) {
            break;
        }
        expected.push_back(normalize_expected(item));
        Py_DECREF(item);
    }
    Py_DECREF(exp_iter);

    const std::wstring root_final = final_path_for_dir(root);
    std::vector<VerifyResult> results(jobs.size());
    const int n_threads = resolve_threads(threads);

    {
        Py_BEGIN_ALLOW_THREADS
        std::atomic<size_t> next{0};
        auto worker = [&]() {
            while (true) {
                const size_t i = next.fetch_add(1);
                if (i >= jobs.size()) {
                    break;
                }
                VerifyJob& job = jobs[i];
                std::wstring rel;
                if (!normalize_rel(job.raw, rel)) {
                    results[i] = {VerifyStatus::InvalidPath};
                    continue;
                }
                job.rel = std::move(rel);
                if (i >= expected.size()) {
                    // Pair by position like Python's zip(strict=False): an entry
                    // without a matching expected hash is ignored, not failed.
                    continue;
                }
                job.expected = expected[i];
                results[i] = run_verify_job(job, root_final);
            }
        };
        std::vector<std::thread> pool;
        const size_t n = std::min<size_t>(static_cast<size_t>(n_threads), jobs.size());
        pool.reserve(n);
        for (size_t i = 0; i < n; ++i) {
            pool.emplace_back(worker);
        }
        for (auto& t : pool) {
            t.join();
        }
        Py_END_ALLOW_THREADS
    }

    PyObject* out = PyList_New(0);
    if (out == nullptr) {
        return nullptr;
    }
    for (size_t i = 0; i < jobs.size(); ++i) {
        const VerifyResult& result = results[i];
        if (result.status == VerifyStatus::Ok) {
            continue;
        }
        std::string label;
        const char* reason;
        switch (result.status) {
            case VerifyStatus::InvalidPath:
                label = wstring_to_utf8(jobs[i].raw);
                reason = "invalid_path";
                break;
            case VerifyStatus::Missing:
                label = wstring_to_utf8(jobs[i].rel);
                reason = "missing";
                break;
            case VerifyStatus::Unreadable:
                label = wstring_to_utf8(jobs[i].rel);
                reason = "unreadable";
                break;
            case VerifyStatus::Modified:
                label = wstring_to_utf8(jobs[i].rel);
                reason = "modified";
                break;
            case VerifyStatus::Ok:
                continue;
        }
        PyObject* entry = PyUnicode_FromString((label + ":" + reason).c_str());
        if (entry == nullptr) {
            Py_DECREF(out);
            return nullptr;
        }
        if (PyList_Append(out, entry) != 0) {
            Py_DECREF(entry);
            Py_DECREF(out);
            return nullptr;
        }
        Py_DECREF(entry);
    }
    return out;
}

// ---------------------------------------------------------------------------
// Module definition
// ---------------------------------------------------------------------------

PyMethodDef kMethods[] = {
    {"sha256_file", py_sha256_file, METH_VARARGS, "Hash one file with SHA-256."},
    {"sha256_files", reinterpret_cast<PyCFunction>(py_sha256_files),
     METH_VARARGS | METH_KEYWORDS, "Hash multiple files in parallel."},
    {"verify_manifest_files", reinterpret_cast<PyCFunction>(py_verify_manifest_files),
     METH_VARARGS | METH_KEYWORDS, "Verify manifest entries against the bundle root."},
    {nullptr, nullptr, 0, nullptr},
};

PyModuleDef kModule = {
    PyModuleDef_HEAD_INIT,
    "_native_core",
    "Local AI Hub native core (SHA-256 + manifest verification).",
    -1,
    kMethods,
    nullptr,
    nullptr,
    nullptr,
    nullptr,
};

}  // namespace lah_native

PyMODINIT_FUNC PyInit__native_core() {
    return PyModule_Create(&lah_native::kModule);
}

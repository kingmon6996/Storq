#include <pybind11/pybind11.h>
#include <pybind11/chrono.h>
#include <pybind11/stl.h>
#include <pybind11/stl/filesystem.h>

#include <sqlite3.h>
#include <storq/storq.hpp>
#include <storq/adapters/sqlite/sqlite_adapter.hpp>

namespace pybind11 {
namespace py = pybind11;

namespace {

std::vector<py::object> positional_parameters(const py::args& args) {
    std::vector<py::object> parameters;
    if (args.size() == 1 && py::isinstance<py::tuple>(args[0])) {
        py::tuple tuple = py::reinterpret_borrow<py::tuple>(args[0]);
        for (py::handle item : tuple) {
            parameters.push_back(py::reinterpret_borrow<py::object>(item));
        }
        return parameters;
    }
    if (args.size() == 1 && py::isinstance<py::list>(args[0])) {
        py::list list = py::reinterpret_borrow<py::list>(args[0]);
        for (py::handle item : list) {
            parameters.push_back(py::reinterpret_borrow<py::object>(item));
        }
        return parameters;
    }
    for (py::handle item : args) {
        parameters.push_back(py::reinterpret_borrow<py::object>(item));
    }
    return parameters;
}

void raise_sqlite_error(storq::SQLiteConnection& connection, int result) {
    sqlite3* handle = connection.handle();
    int code = handle ? sqlite3_extended_errcode(handle) : result;
    if (code == SQLITE_OK) code = result;
    std::string message = handle ? sqlite3_errmsg(handle) : sqlite3_errstr(result);
    if (message == "not an error") message = sqlite3_errstr(result);
    connection.observe_sqlite_error(code, message);
    throw py::value_error(message);
}

void ensure_write_allowed(storq::SQLiteConnection& connection,
                          sqlite3_stmt* statement) {
    if (sqlite3_stmt_readonly(statement)) return;
    auto result = connection.ensure_writes_allowed();
    if (!result) throw storq::StorqException(result.error());
}

void bind_result(storq::SQLiteConnection& connection, int result) {
    if (result != SQLITE_OK) raise_sqlite_error(connection, result);
}

void bind_parameter(storq::SQLiteConnection& connection, sqlite3_stmt* statement,
                    int index, const py::object& value) {
    if (value.is_none()) {
        bind_result(connection, sqlite3_bind_null(statement, index));
    } else if (py::isinstance<py::bool_>(value)) {
        bind_result(connection, sqlite3_bind_int(
            statement, index, py::cast<bool>(value) ? 1 : 0));
    } else if (py::isinstance<py::int_>(value)) {
        const long long integer = py::cast<long long>(value);
        bind_result(connection, sqlite3_bind_int64(
            statement, index, static_cast<sqlite3_int64>(integer)));
    } else if (py::isinstance<py::float_>(value)) {
        bind_result(connection, sqlite3_bind_double(
            statement, index, py::cast<double>(value)));
    } else if (py::isinstance<py::str>(value)) {
        const std::string text = py::cast<std::string>(value);
        bind_result(connection, sqlite3_bind_text(
            statement, index, text.c_str(),
            static_cast<int>(text.size()), SQLITE_TRANSIENT));
    } else if (py::isinstance<py::bytes>(value) || py::isinstance<py::bytearray>(value)) {
        py::bytes bytes = py::isinstance<py::bytes>(value)
            ? py::reinterpret_borrow<py::bytes>(value)
            : py::bytes(py::reinterpret_borrow<py::bytearray>(value));
        char* data = PYBIND11_BYTES_AS_STRING(bytes.ptr());
        const Py_ssize_t size = PYBIND11_BYTES_SIZE(bytes.ptr());
        bind_result(connection, sqlite3_bind_blob(
            statement, index, data, static_cast<int>(size), SQLITE_TRANSIENT));
    } else {
        throw py::type_error("SQLite parameters must be None, bool, int, float, str, or bytes");
    }
}

void bind_parameters(storq::SQLiteConnection& connection,
                     sqlite3_stmt* statement, const std::string& sql,
                     const py::args& args) {
    if (args.size() == 1 && py::isinstance<py::dict>(args[0])) {
        py::dict parameters = py::reinterpret_borrow<py::dict>(args[0]);
        for (auto item : parameters) {
            const std::string name = py::cast<std::string>(item.first);
            const std::string candidates[] = {":" + name, "@" + name, "$" + name};
            int index = 0;
            for (const auto& candidate : candidates) {
                index = sqlite3_bind_parameter_index(statement, candidate.c_str());
                if (index != 0) break;
            }
            if (index == 0) {
                throw py::key_error("Unknown named SQLite parameter: " + name);
            }
            bind_parameter(connection, statement, index,
                           py::reinterpret_borrow<py::object>(item.second));
        }
        return;
    }

    const auto parameters = positional_parameters(args);
    for (std::size_t index = 0; index < parameters.size(); ++index) {
        bind_parameter(connection, statement, static_cast<int>(index + 1),
                       parameters[index]);
    }
}

void execute_statement(storq::SQLiteConnection& connection, const std::string& sql,
                       const py::args& args) {
    if (!connection.is_open()) {
        throw storq::StorqException(storq::StorqError{
            storq::ErrorCategory::Runtime, storq::ErrorCode::InvalidState,
            "SQLite connection is closed.", {}});
    }
    sqlite3* handle = connection.handle();
    sqlite3_stmt* statement = nullptr;
    const int prepare_result =
        sqlite3_prepare_v2(handle, sql.c_str(), -1, &statement, nullptr);
    if (prepare_result != SQLITE_OK) {
        std::string message = sqlite3_errmsg(handle);
        connection.observe_sqlite_error(sqlite3_extended_errcode(handle), message);
        if (statement) sqlite3_finalize(statement);
        throw py::value_error(message);
    }
    try {
        ensure_write_allowed(connection, statement);
        bind_parameters(connection, statement, sql, args);
        const int result = sqlite3_step(statement);
        if (result != SQLITE_DONE) {
            raise_sqlite_error(connection, result);
        }
        sqlite3_finalize(statement);
    } catch (...) {
        sqlite3_finalize(statement);
        throw;
    }
}

py::list fetch_statement(storq::SQLiteConnection& connection, const std::string& sql,
                         const py::args& args) {
    if (!connection.is_open()) {
        throw storq::StorqException(storq::StorqError{
            storq::ErrorCategory::Runtime, storq::ErrorCode::InvalidState,
            "SQLite connection is closed.", {}});
    }
    sqlite3* handle = connection.handle();
    sqlite3_stmt* statement = nullptr;
    const int prepare_result =
        sqlite3_prepare_v2(handle, sql.c_str(), -1, &statement, nullptr);
    if (prepare_result != SQLITE_OK) {
        std::string message = sqlite3_errmsg(handle);
        connection.observe_sqlite_error(sqlite3_extended_errcode(handle), message);
        if (statement) sqlite3_finalize(statement);
        throw py::value_error(message);
    }
    py::list rows;
    try {
        ensure_write_allowed(connection, statement);
        bind_parameters(connection, statement, sql, args);
        const int column_count = sqlite3_column_count(statement);
        int result = SQLITE_OK;
        while ((result = sqlite3_step(statement)) == SQLITE_ROW) {
            py::list row;
            for (int column = 0; column < column_count; ++column) {
                const int type = sqlite3_column_type(statement, column);
                if (type == SQLITE_NULL) {
                    row.append(py::none());
                } else if (type == SQLITE_INTEGER) {
                    row.append(py::int_(sqlite3_column_int64(statement, column)));
                } else if (type == SQLITE_FLOAT) {
                    row.append(py::float_(sqlite3_column_double(statement, column)));
                } else if (type == SQLITE_BLOB) {
                    const void* data = sqlite3_column_blob(statement, column);
                    const int size = sqlite3_column_bytes(statement, column);
                    row.append(py::bytes(static_cast<const char*>(data), size));
                } else {
                    const unsigned char* text = sqlite3_column_text(statement, column);
                    const int size = sqlite3_column_bytes(statement, column);
                    row.append(py::str(reinterpret_cast<const char*>(text),
                                       static_cast<std::size_t>(size)));
                }
            }
            rows.append(row);
        }
        if (result != SQLITE_DONE) raise_sqlite_error(connection, result);
        sqlite3_finalize(statement);
        return rows;
    } catch (...) {
        sqlite3_finalize(statement);
        throw;
    }
}

} // namespace

void bind_adapters(module_& module) {
    using namespace storq;

    py::enum_<DatabaseEngine>(module, "DatabaseEngine")
        .value("SQLite", DatabaseEngine::SQLite)
        .value("Unknown", DatabaseEngine::Unknown)
        .export_values();

    py::enum_<AdapterState>(module, "AdapterState")
        .value("Uninitialized", AdapterState::Uninitialized)
        .value("Initializing", AdapterState::Initializing)
        .value("Ready", AdapterState::Ready)
        .value("Connected", AdapterState::Connected)
        .value("Failed", AdapterState::Failed)
        .value("ShuttingDown", AdapterState::ShuttingDown)
        .value("Stopped", AdapterState::Stopped)
        .export_values();

    py::class_<AdapterConfig>(module, "AdapterConfig")
        .def(py::init<>())
        .def_readwrite("database_path", &AdapterConfig::database_path)
        .def_readwrite("settings", &AdapterConfig::settings);

    py::class_<DatabaseConnectionConfig>(module, "DatabaseConnectionConfig")
        .def(py::init<>())
        .def_readwrite("database_path", &DatabaseConnectionConfig::database_path)
        .def_readwrite("read_only", &DatabaseConnectionConfig::read_only)
        .def_readwrite("timeout", &DatabaseConnectionConfig::timeout);

    py::class_<DatabaseMetadata>(module, "DatabaseMetadata")
        .def_readonly("engine", &DatabaseMetadata::engine)
        .def_readonly("engine_version", &DatabaseMetadata::engine_version)
        .def_readonly("file_size", &DatabaseMetadata::file_size)
        .def_readonly("page_size", &DatabaseMetadata::page_size)
        .def_readonly("page_count", &DatabaseMetadata::page_count)
        .def_readonly("encoding", &DatabaseMetadata::encoding)
        .def_readonly("journal_mode", &DatabaseMetadata::journal_mode);

    py::class_<SnapshotRequest>(module, "SnapshotRequest")
        .def(py::init<>())
        .def_readwrite("source_database", &SnapshotRequest::source_database)
        .def_readwrite("destination", &SnapshotRequest::destination)
        .def_readwrite("crash_scenario_id", &SnapshotRequest::crash_scenario_id);

    py::class_<SnapshotMetadata>(module, "SnapshotMetadata")
        .def_readonly("snapshot_id", &SnapshotMetadata::snapshot_id)
        .def_readonly("source_database", &SnapshotMetadata::source_database)
        .def_readonly("destination", &SnapshotMetadata::destination)
        .def_readonly("created_at", &SnapshotMetadata::created_at)
        .def_readonly("engine", &SnapshotMetadata::engine)
        .def_readonly("consistent", &SnapshotMetadata::consistent)
        .def_readonly("size", &SnapshotMetadata::size)
        .def_readonly("crash_scenario_id", &SnapshotMetadata::crash_scenario_id);

    py::class_<SQLiteSnapshot>(module, "SQLiteSnapshot")
        .def(py::init<>())
        .def("create", [](SQLiteSnapshot& snapshot, const SnapshotRequest& request) {
            auto result = snapshot.create(request);
            if (!result) throw StorqException(result.error());
        })
        .def("validate", [](SQLiteSnapshot& snapshot) {
            auto result = snapshot.validate();
            if (!result) throw StorqException(result.error());
        })
        .def("restore", [](SQLiteSnapshot& snapshot, const std::filesystem::path& destination) {
            auto result = snapshot.restore(destination);
            if (!result) throw StorqException(result.error());
        })
        .def("remove", [](SQLiteSnapshot& snapshot) {
            auto result = snapshot.remove();
            if (!result) throw StorqException(result.error());
        })
        .def_property_readonly("metadata", &SQLiteSnapshot::metadata);

    py::class_<SQLiteTransaction, std::shared_ptr<SQLiteTransaction>>(module, "SQLiteTransaction")
        .def("begin", [](SQLiteTransaction& transaction) {
            auto result = transaction.begin();
            if (!result) throw StorqException(result.error());
        })
        .def("commit", [](SQLiteTransaction& transaction) {
            auto result = transaction.commit();
            if (!result) throw StorqException(result.error());
        })
        .def("rollback", [](SQLiteTransaction& transaction) {
            auto result = transaction.rollback();
            if (!result) throw StorqException(result.error());
        })
        .def_property_readonly("is_active", &SQLiteTransaction::is_active)
        .def("execute", [](SQLiteTransaction& transaction, const std::string& sql,
                           py::args args) {
            execute_statement(transaction.connection(), sql, args);
        })
        .def("fetchall", [](SQLiteTransaction& transaction, const std::string& sql,
                            py::args args) {
            return fetch_statement(transaction.connection(), sql, args);
        })
        .def("__enter__", [](SQLiteTransaction& transaction) -> SQLiteTransaction& {
            auto result = transaction.begin();
            if (!result) throw StorqException(result.error());
            return transaction;
        }, py::return_value_policy::reference)
        .def("__exit__", [](SQLiteTransaction& transaction,
                            py::object exception_type,
                            py::object exception_value,
                            py::object traceback) {
            if (!exception_type.is_none() || !exception_value.is_none() || !traceback.is_none()) {
                auto result = transaction.rollback();
                if (!result) throw StorqException(result.error());
                return false;
            }
            auto result = transaction.commit();
            if (!result) {
                auto commit_error = result.error();
                if (transaction.is_active()) {
                    auto rollback = transaction.rollback();
                    if (!rollback) {
                        auto rollback_error = rollback.error();
                        rollback_error.metadata.emplace(
                            "commit_error", commit_error.message);
                        throw StorqException(std::move(rollback_error));
                    }
                }
                throw StorqException(std::move(commit_error));
            }
            return false;
        });

    py::class_<SQLiteConnection, std::shared_ptr<SQLiteConnection>>(module, "SQLiteConnection")
        .def("open", [](SQLiteConnection& connection) {
            auto result = connection.open();
            if (!result) throw StorqException(result.error());
        })
        .def("close", [](SQLiteConnection& connection) {
            auto result = connection.close();
            if (!result) throw StorqException(result.error());
        })
        .def_property_readonly("is_open", &SQLiteConnection::is_open)
        .def_property_readonly("in_transaction", &SQLiteConnection::in_transaction)
        .def_property_readonly("is_healthy", &SQLiteConnection::is_healthy)
        .def_property_readonly("health_error", &SQLiteConnection::health_error)
        .def("_changes", &SQLiteConnection::changes)
        .def("_mark_unhealthy", &SQLiteConnection::mark_unhealthy)
        .def("_statement_is_read_only", [](SQLiteConnection& connection,
                                            const std::string& sql) {
            if (!connection.is_open()) {
                throw StorqException(StorqError{
                    ErrorCategory::Runtime, ErrorCode::InvalidState,
                    "SQLite connection is closed.", {}});
            }
            sqlite3_stmt* statement = nullptr;
            const int result = sqlite3_prepare_v2(
                connection.handle(), sql.c_str(), -1, &statement, nullptr);
            if (result != SQLITE_OK) {
                if (statement) sqlite3_finalize(statement);
                raise_sqlite_error(connection, result);
            }
            const bool read_only = !statement || sqlite3_stmt_readonly(statement);
            const int finalize_result = statement
                ? sqlite3_finalize(statement) : SQLITE_OK;
            if (finalize_result != SQLITE_OK) {
                raise_sqlite_error(connection, finalize_result);
            }
            return read_only;
        })
        .def("metadata", [](SQLiteConnection& connection) {
            auto result = connection.metadata();
            if (!result) throw StorqException(result.error());
            return result.value();
        })
        .def("synchronize", [](SQLiteConnection& connection) {
            auto result = connection.synchronize();
            if (!result) throw StorqException(result.error());
        })
        .def("execute", [](SQLiteConnection& connection, const std::string& sql,
                           py::args args) {
            execute_statement(connection, sql, args);
        })
        .def("fetchall", [](SQLiteConnection& connection, const std::string& sql,
                            py::args args) {
            return fetch_statement(connection, sql, args);
        })
        .def("transaction", [](SQLiteConnection& connection) {
            auto result = connection.transaction();
            if (!result) throw StorqException(result.error());
            return std::static_pointer_cast<SQLiteTransaction>(result.value());
        })
        .def("__enter__", [](SQLiteConnection& connection) -> SQLiteConnection& {
            auto result = connection.open();
            if (!result) throw StorqException(result.error());
            return connection;
        }, py::return_value_policy::reference)
        .def("__exit__", [](SQLiteConnection& connection,
                            py::object, py::object, py::object) {
            auto result = connection.close();
            if (!result) throw StorqException(result.error());
            return false;
        });

    py::class_<SQLiteAdapter, std::shared_ptr<SQLiteAdapter>>(module, "SQLiteAdapter")
        .def(py::init<>())
        .def("initialize", [](SQLiteAdapter& adapter, AdapterConfig config) {
            auto result = adapter.initialize(config);
            if (!result) throw StorqException(result.error());
        })
        .def("shutdown", [](SQLiteAdapter& adapter) {
            auto result = adapter.shutdown();
            if (!result) throw StorqException(result.error());
        })
        .def("can_open", [](SQLiteAdapter& adapter, const std::filesystem::path& path) {
            auto result = adapter.can_open(path);
            if (!result) throw StorqException(result.error());
            return result.value();
        })
        .def("connect", [](SQLiteAdapter& adapter, DatabaseConnectionConfig config) {
            auto result = adapter.connect(config);
            if (!result) throw StorqException(result.error());
            return std::static_pointer_cast<SQLiteConnection>(result.value());
        })
        .def_property_readonly("engine", &SQLiteAdapter::engine)
        .def_property_readonly("name", &SQLiteAdapter::name)
        .def_property_readonly("version", &SQLiteAdapter::version)
        .def_property_readonly("state", &SQLiteAdapter::state);

    py::class_<SQLiteInspector>(module, "SQLiteInspector")
        .def(py::init<>())
        .def("inspect", [](SQLiteInspector& inspector, const std::filesystem::path& path) {
            auto result = inspector.inspect(path);
            if (!result) throw StorqException(result.error());
            return result.value();
        });
}
}

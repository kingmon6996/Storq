#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <pybind11/stl/filesystem.h>

#include <storq/storq.hpp>
#include <storq/analysis/page_analyzer.hpp>
#include <storq/wal/wal_analyzer.hpp>

namespace pybind11 {
namespace py = pybind11;

void bind_inspection(module_& module) {
    using namespace storq;

    py::enum_<CorruptionType>(module, "CorruptionType")
        .value("InvalidPageType", CorruptionType::InvalidPageType)
        .value("InvalidPageHeader", CorruptionType::InvalidPageHeader)
        .value("InvalidCellPointer", CorruptionType::InvalidCellPointer)
        .value("InvalidCellBoundary", CorruptionType::InvalidCellBoundary)
        .value("OverlappingCells", CorruptionType::OverlappingCells)
        .value("InvalidFreeblock", CorruptionType::InvalidFreeblock)
        .value("FreeblockCycle", CorruptionType::FreeblockCycle)
        .value("InvalidVarint", CorruptionType::InvalidVarint)
        .value("InvalidChildReference", CorruptionType::InvalidChildReference)
        .value("InvalidOverflowReference", CorruptionType::InvalidOverflowReference)
        .value("OverflowCycle", CorruptionType::OverflowCycle)
        .value("InvalidPageRelationship", CorruptionType::InvalidPageRelationship)
        .value("InvalidSpaceAccounting", CorruptionType::InvalidSpaceAccounting)
        .value("UnreachablePage", CorruptionType::UnreachablePage)
        .value("Unknown", CorruptionType::Unknown);

    py::enum_<CorruptionSeverity>(module, "CorruptionSeverity")
        .value("Low", CorruptionSeverity::Low)
        .value("Medium", CorruptionSeverity::Medium)
        .value("High", CorruptionSeverity::High)
        .value("Critical", CorruptionSeverity::Critical);

    py::class_<CorruptionFinding>(module, "CorruptionFinding")
        .def_readonly("type", &CorruptionFinding::type)
        .def_readonly("severity", &CorruptionFinding::severity)
        .def_readonly("page_number", &CorruptionFinding::page_number)
        .def_readonly("byte_offset", &CorruptionFinding::byte_offset)
        .def_readonly("description", &CorruptionFinding::description)
        .def_readonly("expected", &CorruptionFinding::expected)
        .def_readonly("observed", &CorruptionFinding::observed)
        .def_readonly("confirmed", &CorruptionFinding::confirmed);

    py::class_<PageAnalysisLimits>(module, "PageAnalysisLimits")
        .def(py::init<>())
        .def_readwrite("maximum_pages", &PageAnalysisLimits::maximum_pages)
        .def_readwrite("maximum_cells_per_page", &PageAnalysisLimits::maximum_cells_per_page)
        .def_readwrite("maximum_overflow_chain_depth", &PageAnalysisLimits::maximum_overflow_chain_depth)
        .def_readwrite("maximum_btree_depth", &PageAnalysisLimits::maximum_btree_depth)
        .def_readwrite("maximum_relationship_nodes", &PageAnalysisLimits::maximum_relationship_nodes)
        .def_readwrite("maximum_findings", &PageAnalysisLimits::maximum_findings)
        .def_readwrite("maximum_memory_bytes", &PageAnalysisLimits::maximum_memory_bytes);

    py::class_<PageAnalysisOptions>(module, "PageAnalysisOptions")
        .def(py::init<>())
        .def_readwrite("limits", &PageAnalysisOptions::limits)
        .def_readwrite("follow_overflow_chains", &PageAnalysisOptions::follow_overflow_chains)
        .def_readwrite("validate_relationships", &PageAnalysisOptions::validate_relationships);

    py::class_<DatabasePageAnalysisResult>(module, "DatabasePageAnalysisResult")
        .def_readonly("complete_analysis", &DatabasePageAnalysisResult::complete_analysis)
        .def_readonly("total_pages_analyzed", &DatabasePageAnalysisResult::total_pages_analyzed)
        .def_readonly("valid_pages", &DatabasePageAnalysisResult::valid_pages)
        .def_readonly("pages_with_warnings", &DatabasePageAnalysisResult::pages_with_warnings)
        .def_readonly("corrupted_pages", &DatabasePageAnalysisResult::corrupted_pages)
        .def_readonly("unsupported_pages", &DatabasePageAnalysisResult::unsupported_pages)
        .def_readonly("total_findings", &DatabasePageAnalysisResult::total_findings)
        .def_readonly("relationships", &DatabasePageAnalysisResult::relationships)
        .def_readonly("findings", &DatabasePageAnalysisResult::findings);

    py::enum_<WALIssueType>(module, "WALIssueType")
        .value("InvalidMagic", WALIssueType::InvalidMagic)
        .value("UnsupportedVersion", WALIssueType::UnsupportedVersion)
        .value("InvalidPageSize", WALIssueType::InvalidPageSize)
        .value("InvalidHeaderChecksum", WALIssueType::InvalidHeaderChecksum)
        .value("InvalidFrameChecksum", WALIssueType::InvalidFrameChecksum)
        .value("InvalidSalt", WALIssueType::InvalidSalt)
        .value("InvalidPageNumber", WALIssueType::InvalidPageNumber)
        .value("TruncatedHeader", WALIssueType::TruncatedHeader)
        .value("TruncatedFrame", WALIssueType::TruncatedFrame)
        .value("InvalidFrameBoundary", WALIssueType::InvalidFrameBoundary)
        .value("InvalidTransactionBoundary", WALIssueType::InvalidTransactionBoundary)
        .value("InvalidDatabaseSize", WALIssueType::InvalidDatabaseSize)
        .value("IncompleteTransaction", WALIssueType::IncompleteTransaction)
        .value("Unknown", WALIssueType::Unknown);

    py::enum_<WALIssueSeverity>(module, "WALIssueSeverity")
        .value("Information", WALIssueSeverity::Information)
        .value("Warning", WALIssueSeverity::Warning)
        .value("Error", WALIssueSeverity::Error)
        .value("Critical", WALIssueSeverity::Critical);

    py::class_<WALIssue>(module, "WALIssue")
        .def_readonly("type", &WALIssue::type)
        .def_readonly("severity", &WALIssue::severity)
        .def_readonly("frame_number", &WALIssue::frame_number)
        .def_readonly("byte_offset", &WALIssue::byte_offset)
        .def_readonly("description", &WALIssue::description)
        .def_readonly("expected", &WALIssue::expected)
        .def_readonly("observed", &WALIssue::observed)
        .def_readonly("valid", &WALIssue::valid);

    py::class_<WALAnalysisLimits>(module, "WALAnalysisLimits")
        .def(py::init<>())
        .def_readwrite("maximum_frames", &WALAnalysisLimits::maximum_frames)
        .def_readwrite("maximum_transactions", &WALAnalysisLimits::maximum_transactions)
        .def_readwrite("maximum_timeline_events", &WALAnalysisLimits::maximum_timeline_events)
        .def_readwrite("maximum_issues", &WALAnalysisLimits::maximum_issues)
        .def_readwrite("maximum_memory_bytes", &WALAnalysisLimits::maximum_memory_bytes)
        .def_readwrite("frame_batch_size", &WALAnalysisLimits::frame_batch_size);

    py::class_<WALAnalysisOptions>(module, "WALAnalysisOptions")
        .def(py::init<>())
        .def_readwrite("limits", &WALAnalysisOptions::limits);

    py::class_<WALAnalysisReport>(module, "WALAnalysisReport")
        .def_readonly("file_size", &WALAnalysisReport::file_size)
        .def_readonly("total_frames", &WALAnalysisReport::total_frames)
        .def_readonly("valid_frames", &WALAnalysisReport::valid_frames)
        .def_readonly("invalid_frames", &WALAnalysisReport::invalid_frames)
        .def_readonly("committed_transactions", &WALAnalysisReport::committed_transactions)
        .def_readonly("incomplete_transactions", &WALAnalysisReport::incomplete_transactions)
        .def_readonly("last_commit_frame", &WALAnalysisReport::last_commit_frame)
        .def_readonly("header_valid", &WALAnalysisReport::header_valid)
        .def_readonly("checksums_valid", &WALAnalysisReport::checksums_valid)
        .def_readonly("structurally_valid", &WALAnalysisReport::structurally_valid)
        .def_readonly("complete_analysis", &WALAnalysisReport::complete_analysis)
        .def_readonly("issues", &WALAnalysisReport::issues);

    module.def("scan_database_pages",
               [](const std::filesystem::path& path, PageAnalysisOptions options) {
                   Runtime runtime;
                   auto initialized = runtime.initialize();
                   if (!initialized) throw StorqException(initialized.error());
                   PageAnalyzer analyzer(runtime);
                   auto analyzer_initialized = analyzer.initialize();
                   if (!analyzer_initialized) {
                       static_cast<void>(runtime.shutdown());
                       throw StorqException(analyzer_initialized.error());
                   }
                   auto result = analyzer.scan_database(path, options);
                   auto analyzer_shutdown = analyzer.shutdown();
                   static_cast<void>(runtime.shutdown());
                   if (!result) throw StorqException(result.error());
                   if (!analyzer_shutdown) throw StorqException(analyzer_shutdown.error());
                   return result.value();
               },
               py::arg("path"),
               py::arg("options") = PageAnalysisOptions());

    module.def("inspect_sqlite_wal",
               [](const std::filesystem::path& path, WALAnalysisOptions options) {
                   Runtime runtime;
                   auto initialized = runtime.initialize();
                   if (!initialized) throw StorqException(initialized.error());
                   WALAnalyzer analyzer(runtime);
                   auto analyzer_initialized = analyzer.initialize();
                   if (!analyzer_initialized) {
                       static_cast<void>(runtime.shutdown());
                       throw StorqException(analyzer_initialized.error());
                   }
                   auto result = analyzer.inspect(path, options);
                   auto analyzer_shutdown = analyzer.shutdown();
                   static_cast<void>(runtime.shutdown());
                   if (!result) throw StorqException(result.error());
                   if (!analyzer_shutdown) throw StorqException(analyzer_shutdown.error());
                   return result.value();
               },
               py::arg("path"),
               py::arg("options") = WALAnalysisOptions());

    py::enum_<DatabaseFormat>(module, "DatabaseFormat")
        .value("Unknown", DatabaseFormat::Unknown)
        .value("SQLite", DatabaseFormat::SQLite)
        .value("Storq", DatabaseFormat::Storq);

    py::class_<FormatInspectionResult>(module, "FormatInspectionResult")
        .def_readonly("format", &FormatInspectionResult::format)
        .def_readonly("file_size", &FormatInspectionResult::file_size)
        .def_readonly("page_size", &FormatInspectionResult::page_size)
        .def_readonly("page_count", &FormatInspectionResult::page_count)
        .def_readonly("header_valid", &FormatInspectionResult::header_valid)
        .def_readonly("structure_valid", &FormatInspectionResult::structure_valid);

    module.def("inspect_format", [](const std::filesystem::path& path) {
        Runtime runtime;
        auto initialized = runtime.initialize();
        if (!initialized) throw StorqException(initialized.error());
        FormatInspector inspector(runtime);
        auto inspector_initialized = inspector.initialize();
        if (!inspector_initialized) {
            static_cast<void>(runtime.shutdown());
            throw StorqException(inspector_initialized.error());
        }
        auto result = inspector.inspect(path);
        auto inspector_shutdown = inspector.shutdown();
        static_cast<void>(runtime.shutdown());
        if (!result) throw StorqException(result.error());
        if (!inspector_shutdown) throw StorqException(inspector_shutdown.error());
        return result.value();
    });

    py::class_<StorqFormatMetadata>(module, "StorqFormatMetadata")
        .def_readonly("database_uuid_string", &StorqFormatMetadata::database_uuid_string)
        .def_property_readonly("version_major", [](const StorqFormatMetadata& metadata) { return metadata.header.major_version; })
        .def_property_readonly("version_minor", [](const StorqFormatMetadata& metadata) { return metadata.header.minor_version; })
        .def_property_readonly("version", [](const StorqFormatMetadata& metadata) {
            return std::to_string(metadata.header.major_version) + "." + std::to_string(metadata.header.minor_version);
        })
        .def_property_readonly("page_size", [](const StorqFormatMetadata& metadata) { return metadata.header.page_size; })
        .def_property_readonly("page_count", [](const StorqFormatMetadata& metadata) { return metadata.header.page_count; })
        .def_readonly("physical_file_size", &StorqFormatMetadata::physical_file_size)
        .def_readonly("metadata_generation", &StorqFormatMetadata::metadata_generation);

    module.def("supported_storq_page_sizes", []() {
        return std::vector<std::uint32_t>{4096, 8192, 16384, 32768, 65536};
    });
    module.def("create_storq_database", [](const std::filesystem::path& path, std::uint32_t page_size) {
        auto result = StorqFormat::create(path, page_size);
        if (!result) throw StorqException(result.error());
    });
    module.def("inspect_storq_database", [](const std::filesystem::path& path) {
        auto result = StorqFormat::open(path, true);
        if (!result) throw StorqException(result.error());
        return result.value();
    });
}
}

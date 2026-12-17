"""Exception hierarchy for the Quantitative Trading Research OS.

Every exception raised deliberately by this system descends from :class:`QtrosError`.
A single root means a caller can distinguish "the system detected a problem and said
so" from "the system hit an unhandled bug", which is the distinction that matters
when a multi-year backtest aborts at minute forty.

Design rules:
    * Exceptions carry structured context, never only a formatted string. The context
      dictionary is emitted verbatim into the structured log, so a failure is
      queryable after the fact rather than only readable.
    * No exception in this module is raised for control flow. Every one of them means
      a human must look at something.
"""

from __future__ import annotations


class QtrosError(Exception):
    """Root of every deliberate exception in the system.

    Args:
        message: Human-readable description of what went wrong.
        **context: Structured key/value detail attached to the error and forwarded
            to the structured logger. Values should be JSON-serialisable.
    """

    def __init__(self, message: str, **context: object) -> None:
        super().__init__(message)
        self.message: str = message
        self.context: dict[str, object] = dict(context)

    def __str__(self) -> str:
        """Return the message with any structured context appended."""
        if not self.context:
            return self.message
        rendered: str = " ".join(f"{key}={value!r}" for key, value in sorted(self.context.items()))
        return f"{self.message} [{rendered}]"


# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------


class ConfigurationError(QtrosError):
    """Configuration could not be loaded, resolved, or validated."""


class ConfigRootNotFoundError(ConfigurationError):
    """The config folder does not exist (usually the command ran from the wrong folder).

    Context: ``root``.
    """


class ConfigFileNotFoundError(ConfigurationError):
    """A configuration file does not exist.

    Context: ``path``, and where known ``family`` (e.g. ``risk``), ``identifier`` (the
    name asked for), ``available`` (names that do exist), ``setting`` (the YAML key that
    named the missing file) and ``origin`` (the file holding that key).
    """


class ConfigSyntaxError(ConfigurationError):
    """A configuration file is not valid YAML.

    Context: ``path``, and where the parser reports them ``line`` and ``column`` (both
    1-based) and ``problem``.
    """


class ConfigValidationError(ConfigurationError):
    """A configuration file parsed but does not match its schema.

    Context: ``path``, ``errors``: a list of dicts with ``loc`` (dotted setting name),
    ``msg``, ``type`` (the schema library's error code), ``cause`` (class name of our own
    validator error, if any) and, for unknown keys, ``valid_keys``.
    """


class StrategyConfigNotFoundError(ConfigurationError):
    """No strategy config file matches the strategy id and version a backtest names.

    Context: ``strategy_id``, ``strategy_version``, ``searched``, ``available`` (the
    strategy ids that do have a config file).
    """


class UsageError(QtrosError):
    """A command-line option has a value the command cannot accept.

    Context: ``option`` (e.g. ``--log-level``), ``value``, ``valid`` (accepted values).
    """


class RegistryRefusedError(QtrosError):
    """The registry was not rebuilt because that would erase recorded runs.

    Context: ``results_root``, ``registry`` (the file that would be replaced),
    ``recorded_runs``.
    """


# --------------------------------------------------------------------------------------
# Layer 0 — data
# --------------------------------------------------------------------------------------


class DataError(QtrosError):
    """Base class for all Layer 0 failures."""


class WarehouseError(DataError):
    """The DuckDB warehouse could not be opened, migrated, or written."""


class WarehouseOpenError(WarehouseError):
    """The warehouse file could not be opened.

    Context: ``path``, ``read_only``, and ``reason``: ``missing``, ``locked``,
    ``damaged`` or ``unknown``.
    """


class SourceValidationError(DataError):
    """A raw data source failed validation and was not ingested.

    Raised by source registration for: paths outside the declared input root, paths
    resolving inside an output directory (the Cycle 1 self-ingestion guard), missing
    files, header/schema mismatches, and undeclared timezone offsets.
    """


class SourceFolderMissingError(SourceValidationError):
    """The raw-data folder a source reads from does not exist.

    Context: ``source_id``, ``root_path``.
    """


class NoSourceFilesError(SourceValidationError):
    """The raw-data folder has no file matching the source's pattern.

    Context: ``source_id``, ``root_path``, ``glob_pattern``, ``zip_files`` (how many
    ``.zip`` files sit in the folder instead).
    """


class SourceFormatError(SourceValidationError):
    """A raw file does not have the layout the source's config describes.

    Context: ``path``, ``missing`` and ``header`` (the columns the file has).
    """


class IngestionError(DataError):
    """A registered source failed during parsing or loading."""


class SourceParseError(IngestionError):
    """A raw file could not be parsed with the layout the source's config describes.

    Context: ``path``, ``source_id``, ``file_format``, ``cause``.
    """


class TimezoneError(DataError):
    """A timestamp could not be resolved to an unambiguous UTC instant.

    Raised for nonexistent local times (DST spring-forward) and ambiguous local times
    (DST fall-back) when the source declares :attr:`DstPolicy.STRICT_RAISE`.
    """


class CoverageError(DataError):
    """Requested data exists but does not meet the caller's coverage requirements.

    Distinct from :class:`IngestionError`: the data loaded correctly, it is simply
    not good enough to backtest on.
    """


class NoBarsStoredError(CoverageError):
    """The warehouse holds no bars at all for the requested window.

    Context: ``instrument_id``, ``timeframe``, ``start``, ``end``, ``warehouse``.
    """


class CoverageRefusedError(CoverageError):
    """Bars exist but have gaps or defects beyond what the source tolerates.

    Context: the coverage counts (``unexpected_gaps``, ``missing_bar_fraction``, ...).
    """


class SchemaContractError(DataError):
    """A frame violated the MarketFrame schema contract.

    Naive timestamps, non-monotonic ordering, duplicate timestamps, impossible OHLC
    relationships, or missing required columns. These are corruption, not gaps: the
    system rejects them rather than repairing them.
    """


class FingerprintError(DataError):
    """A dataset fingerprint could not be computed deterministically."""


# --------------------------------------------------------------------------------------
# Layer 0.5 — features
# --------------------------------------------------------------------------------------


class FeatureError(QtrosError):
    """Base class for all Layer 0.5 failures."""


class LookaheadDetected(FeatureError):  # noqa: N818 - a finding, not a failure; archived docs cite the name
    """A feature's value at bar *t* changed when data after *t* was removed.

    This is Directive 1 failing, detected mechanically rather than by review. It is
    always fatal: a frame carrying look-ahead bias must never reach a strategy, however
    convenient that would be in the middle of a debugging session.
    """


class DetectorVerificationError(FeatureError):
    """The lag audit failed to detect a known non-causal control.

    Means the detector itself is broken, which invalidates every pass result from the
    same run — not just the control's.
    """

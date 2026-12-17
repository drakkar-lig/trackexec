import numpy as np

# MAP_BLOCK_UINT16_SIZE and MAP_BLOCK_ID_SHIFT were selected
# according to tests giving high compressability of the resulting
# MAP_FILE_SIZE chunks.
MAP_BLOCK_UINT16_SIZE = 4096
MAP_BLOCK_SIZE = MAP_BLOCK_UINT16_SIZE << 1
MAP_BLOCK_ID_SHIFT = 5
MAP_FILE_SIZE = MAP_BLOCK_SIZE << MAP_BLOCK_ID_SHIFT
NUM_BLOCKS_PER_MAP_FILE = (1 << MAP_BLOCK_ID_SHIFT)
MAP_BLOCK_ID_MASK = (NUM_BLOCKS_PER_MAP_FILE - 1)

# Version of the trace format, written to file "format_version" of the
# trace directory. Traces recorded before this file was introduced have
# no such file and are considered as version 1.
TRACE_FORMAT_VERSION = 1

# The sources index is computed from the trace by the reader, and cached in
# directory "log_sources_index" (see srcindex.py).
# Files written with a different version are ignored and recomputed:
# increment the version when changing their format or content, or the number
# of blocks per segment.
SOURCES_INDEX_VERSION = 4
SOURCES_INDEX_SEGMENT_BLOCKS = 50000

# Line numbers start at 1, 0 means unknown.
LINENO_UNDEFINED = 0

# Durations as timestamp (1>>20 second granularity)
SEC_AS_TS = 1048576
MIN_AS_TS = 60 * SEC_AS_TS
HOUR_AS_TS = 60 * MIN_AS_TS
DAY_AS_TS = 24 * HOUR_AS_TS


class OpCodes:
    CALL = np.uint16(65535)
    RETURN = np.uint16(65534)
    TIMESTAMP = np.uint16(65533)
    END = np.uint16(0)  # end of block
    # other opcodes are line numbers

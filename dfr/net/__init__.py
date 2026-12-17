"""Transport DFR : TLS 1.3 avec certificats clients obligatoires (remplace SSH + rsync)."""
PROTOCOL_VERSION = 1
DEFAULT_PORT = 7420
BLOCK_SIZE = 1024 * 1024          # delta par blocs fixes de 1 Mio
DELTA_MIN_SIZE = 16 * 1024 * 1024  # delta seulement au-delà de 16 Mio
CHUNK = 1024 * 1024

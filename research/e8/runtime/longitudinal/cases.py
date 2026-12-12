from itertools import product
from cases import DELIMITERS, ENCODINGS as ORIGINAL_ENCODINGS
ENCODINGS = (*ORIGINAL_ENCODINGS, 'cp1250', 'big5')
SKIPS = (0, 1, 2)
SETTINGS = tuple((f'{enc}+{sep}+{skip}' for enc, sep, skip in product(ENCODINGS, DELIMITERS, SKIPS)))

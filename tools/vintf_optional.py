#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Mark one <hal> entry in a VINTF compatibility matrix as optional="true".
#
# Needed because the A16 device matrix hard-requires
# vendor.samsung.hardware.sysinput AIDL version 2, while P610 ships only the HIDL
# 1.3 service. The A16 client (secinputdev-service.jar) still contains HIDL
# 1.0-1.3 stubs, so the HIDL service is what will actually bind.
#
# Usage: python3 tools/vintf_optional.py <matrix.xml> <hal-name>

import re
import sys


def main():
    path, hal = sys.argv[1], sys.argv[2]
    with open(path) as fh:
        src = fh.read()

    pat = re.compile(r'(<hal\b[^>]*>)(\s*<name>' + re.escape(hal) + r'</name>)')

    def repl(m):
        tag = m.group(1)
        if "optional=" in tag:
            return m.group(0)
        tag = tag[:-1] + ' optional="true">'
        return tag + m.group(2)

    new, n = pat.subn(repl, src)
    if n != 1:
        sys.exit("expected exactly one %s <hal> entry, matched %d" % (hal, n))
    with open(path, "w") as fh:
        fh.write(new)
    print('marked %s optional="true"' % hal)


if __name__ == "__main__":
    main()

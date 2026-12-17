import json
import os
import resource
import sys


def main():
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject

    with os.fdopen(int(sys.argv[1]), 'rb') as stream:
        reader = PdfReader(stream, strict=True)
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 500:
            raise ValueError('invalid_pdf')
        root = reader.trailer['/Root']
        if any(name in root for name in ('/AA', '/AcroForm')):
            raise ValueError('invalid_pdf')
        action = root.get('/OpenAction')
        if action is not None:
            action = action.get_object()
            if not isinstance(action, ArrayObject) or len(action) < 2 or str(action[1]) not in (
                    '/XYZ', '/Fit', '/FitH', '/FitV', '/FitR', '/FitB', '/FitBH', '/FitBV'):
                raise ValueError('invalid_pdf')
        if '/JavaScript' in root.get('/Names', {}):
            raise ValueError('invalid_pdf')
        for page in reader.pages:
            if '/AA' in page:
                raise ValueError('invalid_pdf')
        print(json.dumps({'pages': len(reader.pages)}))


if __name__ == '__main__':
    main()
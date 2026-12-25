"""
Values of a request, wherever the page put them.
"""


def request_values(request):
    """
    The query string and the form body of a request in one QueryDict.

    A view that accepts only a POST still gets its values from callers that
    put them in the address and from callers that put them in the body. A key
    in the body wins over the same key in the address.
    """
    values = request.GET.copy()
    for key in request.POST:
        values.setlist(key, request.POST.getlist(key))
    return values

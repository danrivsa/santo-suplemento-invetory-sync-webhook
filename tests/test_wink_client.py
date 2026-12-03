from __future__ import annotations

import json

import httpx
import pytest

from src.config import Settings
from src.wink_client import WinkStockUpdateError, adjust_price, adjust_stock


@pytest.fixture()
def config() -> Settings:
    return Settings(
        holded_webhook_secret="whsec_test",
        holded_api_key="holded_key_test",
        wink_api_key="wink_key_test",
        wink_inventory_ids="12",
    )


def _mock_response(mocker, response_json=None, status_code=200, raise_for_status=None):
    mock_response = mocker.Mock()
    mock_response.status_code = status_code
    mock_response.json.return_value = response_json or {"summary": {}, "results": []}
    if raise_for_status:
        mock_response.raise_for_status.side_effect = raise_for_status
    else:
        mock_response.raise_for_status = mocker.Mock()
    return mock_response


def _mock_httpx(mocker, response_json=None, status_code=200, raise_for_status=None):
    mock_response = _mock_response(mocker, response_json, status_code, raise_for_status)

    mock_instance = mocker.Mock(post=mocker.Mock(return_value=mock_response))
    mock_cls = mocker.patch("src.wink_client.httpx.Client")
    mock_cls.return_value.__enter__ = mocker.Mock(return_value=mock_instance)
    mock_cls.return_value.__exit__ = mocker.Mock(return_value=False)
    return mock_instance


def _mock_httpx_sequence(mocker, responses):
    mock_responses = [_mock_response(mocker, **response) for response in responses]
    mock_instance = mocker.Mock(post=mocker.Mock(side_effect=mock_responses))
    mock_cls = mocker.patch("src.wink_client.httpx.Client")
    mock_cls.return_value.__enter__ = mocker.Mock(return_value=mock_instance)
    mock_cls.return_value.__exit__ = mocker.Mock(return_value=False)
    return mock_instance


def test_replace_stock(mocker, config):
    instance = _mock_httpx(
        mocker,
        response_json={
            "summary": {"adjustmentsUpdated": 1},
            "results": [{"sku": "ABC-123", "status": "updated"}],
        },
    )

    result = adjust_stock("ABC-123", 105.0, config)

    assert result["summary"]["adjustmentsUpdated"] == 1
    instance.post.assert_called_once()
    assert "adjust-stock-by-sku" in instance.post.call_args[0][0]


def test_sends_replace_operation_with_absolute_quantity(mocker, config):
    instance = _mock_httpx(mocker)

    adjust_stock("ABC-123", 105.0, config)

    body = json.loads(instance.post.call_args[1]["content"])
    assert body["items"] == [{"sku": "ABC-123", "operation": "replace", "quantity": 105}]
    assert body["inventory_ids"] == [12]


def test_fractional_quantity_rounds_to_nearest(mocker, config):
    instance = _mock_httpx(mocker)

    adjust_stock("ABC-123", 3.7, config)

    body = json.loads(instance.post.call_args[1]["content"])
    assert body["items"][0]["quantity"] == 4


def test_zero_stock_is_sent_as_agotado(mocker, config):
    instance = _mock_httpx(mocker)

    adjust_stock("ABC-123", 0.0, config)

    body = json.loads(instance.post.call_args[1]["content"])
    assert body["items"][0] == {"sku": "ABC-123", "operation": "replace", "quantity": 0}


def test_negative_stock_clamps_to_zero(mocker, config):
    instance = _mock_httpx(mocker)

    adjust_stock("ABC-123", -5.0, config)

    body = json.loads(instance.post.call_args[1]["content"])
    assert body["items"][0]["quantity"] == 0


def test_http_error_raises(mocker, config):
    error = httpx.HTTPStatusError(
        "403 Forbidden",
        request=mocker.Mock(),
        response=mocker.Mock(status_code=403),
    )
    _mock_httpx(mocker, raise_for_status=error)

    with pytest.raises(httpx.HTTPStatusError):
        adjust_stock("ABC-123", 10, config)


FAILED_RESULT = {
    "summary": {"adjustmentsUpdated": 0, "adjustmentsFailed": 1},
    "results": [{"sku": "ABC-123", "status": "failed", "reasons": {"negative_result": 1}}],
}
OK_RESULT = {"summary": {"adjustmentsUpdated": 1}, "results": [{"sku": "ABC-123", "status": "updated"}]}


def test_failed_status_is_retried_until_success(mocker, config):
    sleep = mocker.patch("src.wink_client.time.sleep")
    instance = _mock_httpx_sequence(
        mocker,
        [{"response_json": FAILED_RESULT}, {"response_json": FAILED_RESULT}, {"response_json": OK_RESULT}],
    )

    result = adjust_stock("ABC-123", 105.0, config)

    assert result == OK_RESULT
    assert instance.post.call_count == 3
    assert sleep.call_count == 2


def test_partial_status_is_retried(mocker, config):
    sleep = mocker.patch("src.wink_client.time.sleep")
    partial = {
        "summary": {"adjustmentsUpdated": 0, "adjustmentsFailed": 1},
        "results": [{"sku": "ABC-123", "status": "partial", "reasons": {"sku_not_found": 1}}],
    }
    instance = _mock_httpx_sequence(mocker, [{"response_json": partial}, {"response_json": OK_RESULT}])

    result = adjust_stock("ABC-123", 105.0, config)

    assert result == OK_RESULT
    assert instance.post.call_count == 2
    assert sleep.call_count == 1


def test_failed_status_raises_after_three_retries(mocker, config):
    sleep = mocker.patch("src.wink_client.time.sleep")
    instance = _mock_httpx_sequence(mocker, [{"response_json": FAILED_RESULT}] * 4)

    with pytest.raises(WinkStockUpdateError):
        adjust_stock("ABC-123", 105.0, config)

    assert instance.post.call_count == 4
    assert sleep.call_count == 3


def test_successful_status_is_not_retried(mocker, config):
    sleep = mocker.patch("src.wink_client.time.sleep")
    instance = _mock_httpx(mocker, response_json=OK_RESULT)

    adjust_stock("ABC-123", 105.0, config)

    instance.post.assert_called_once()
    sleep.assert_not_called()


def test_update_price(mocker, config):
    instance = _mock_httpx(mocker, response_json={"summary": {"pricesUpdated": 1}, "results": []})

    result = adjust_price("ABC-123", 18.5, config)

    assert result["summary"]["pricesUpdated"] == 1
    assert "update-price-by-sku" in instance.post.call_args[0][0]


def test_update_price_sends_sku_price_and_inventory_ids(mocker, config):
    instance = _mock_httpx(mocker)

    adjust_price("ABC-123", 18.5, config)

    body = json.loads(instance.post.call_args[1]["content"])
    assert body == {"sku": "ABC-123", "price": 18.5, "inventory_ids": [12]}
    assert instance.post.call_args[1]["headers"]["x-api-key"] == "wink_key_test"


def test_update_price_zero_is_sent(mocker, config):
    instance = _mock_httpx(mocker)

    adjust_price("ABC-123", 0.0, config)

    body = json.loads(instance.post.call_args[1]["content"])
    assert body["price"] == 0.0


def test_update_price_http_error_raises(mocker, config):
    error = httpx.HTTPStatusError(
        "422 Unprocessable Entity",
        request=mocker.Mock(),
        response=mocker.Mock(status_code=422),
    )
    _mock_httpx(mocker, raise_for_status=error)

    with pytest.raises(httpx.HTTPStatusError):
        adjust_price("ABC-123", 18.5, config)

# SPDX-License-Identifier: LGPL-2.1-only
# SPDX-FileCopyrightText: 2021-2022 Bastian Krause <bst@pengutronix.de>, Pengutronix

from pexpect import TIMEOUT, EOF
import pytest

from helper import run, run_pexpect

@pytest.mark.parametrize('mode', ('download', 'streaming'))
def test_cancel_before_poll(hawkbit, adjust_config, bundle_assigned, rauc_dbus_install_success,
                            mode):
    """
    Assign distribution containing bundle to target and cancel it right away. Then run
    rauc-hawkbit-updater and make sure it acknowledges the not yet processed action.
    """
    hawkbit.cancel_action()

    config_params = {'client': {'stream_bundle': 'true'}} if mode == 'streaming' else {}
    config = adjust_config(config_params)
    out, err, exitcode = run(f'rauc-hawkbit-updater -c "{config}" -r')

    assert f'Received cancelation for unprocessed action {hawkbit.id["action"]}, acknowledging.' \
            in out
    assert 'Action canceled.' in out
    assert err == ''
    assert exitcode == 0

    cancel = hawkbit.get_action()
    assert cancel['type'] == 'cancel'
    assert cancel['status'] == 'canceled'

    cancel_status = hawkbit.get_action_status()
    assert cancel_status[0]['type'] == 'canceled'
    assert 'Action canceled.' in cancel_status[0]['messages']

def test_cancel_during_download(hawkbit, adjust_config, bundle_assigned, rate_limited_port):
    """
    Assign distribution containing bundle to target. Run rauc-hawkbit-updater configured to
    comminucate via rate-limited proxy with hawkBit. Cancel the assignment once the download
    started and make sure the cancelation is acknowledged and no installation is started.
    """
    port = rate_limited_port('70k')

    config_params = {'client': {'hawkbit_server': f'{hawkbit.host}:{port}'}}
    config = adjust_config(config_params)

    # note: we cannot use -r here since that prevents further polling of the base resource
    # announcing the cancelation
    proc = run_pexpect(f'rauc-hawkbit-updater -c "{config}"')
    proc.expect('Start downloading: ')
    proc.expect(TIMEOUT, timeout=1)

    # assuming:
    # - rauc-hawkbit-updater polls base resource every 5 s for cancelations during download
    # - download of 512 KB bundle @ 70 KB/s takes ~7.3 s
    # -> cancelation should be received and processed before download finishes
    hawkbit.cancel_action()

    # do not wait longer than 5 s (poll interval) + 3 s (processing margin)
    proc.expect(f'Received cancelation for action {hawkbit.id["action"]}', timeout=8)
    proc.expect('Action canceled.')
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=2)
    proc.terminate(force=True)
    proc.expect(EOF)

    cancel = hawkbit.get_action()
    assert cancel['type'] == 'cancel'
    assert cancel['status'] == 'canceled'

    cancel_status = hawkbit.get_action_status()
    assert cancel_status[0]['type'] == 'canceled'
    assert 'Action canceled.' in cancel_status[0]['messages']

def test_cancel_download_only(hawkbit, adjust_config, assign_bundle, rate_limited_port):
    """
    Assign distribution containing bundle to target as "downloadonly" deployment. Run
    rauc-hawkbit-updater configured to communicate via rate-limited proxy with hawkBit. Cancel the
    assignment once the download started and make sure the cancelation is acknowledged.
    """
    # download of 512 KB bundle @ 70 KB/s takes ~7.3 s, see test_cancel_during_download()
    port = rate_limited_port('70k')

    config = adjust_config({'client': {'hawkbit_server': f'{hawkbit.host}:{port}'}})
    assign_bundle(params={'type': 'downloadonly'})

    proc = run_pexpect(f'rauc-hawkbit-updater -c "{config}"')
    proc.expect('Start downloading: ')
    proc.expect(TIMEOUT, timeout=1)

    hawkbit.cancel_action()

    # do not wait longer than 5 s (poll interval) + 3 s (processing margin)
    proc.expect(f'Received cancelation for action {hawkbit.id["action"]}', timeout=8)
    # do not wait longer than the rest of the download takes + margin
    proc.expect('Action canceled.', timeout=15)
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=2)
    proc.terminate(force=True)
    proc.expect(EOF)

    cancel = hawkbit.get_action()
    assert cancel['type'] == 'cancel'
    assert cancel['status'] == 'canceled'

    cancel_status = hawkbit.get_action_status()
    assert cancel_status[0]['type'] == 'canceled'
    assert 'Action canceled.' in cancel_status[0]['messages']

def test_cancel_other_action_during_download(hawkbit, adjust_config, bundle_assigned,
                                             rate_limited_port, rauc_dbus_install_success):
    """
    Assign distribution containing bundle to target. Run rauc-hawkbit-updater configured to
    communicate via rate-limited proxy with hawkBit. Once the download started, let hawkBit drop
    the action without telling the target, assign the distribution again and cancel this second
    action. Make sure the cancelation is acknowledged without affecting the running download: a
    third action must not be processed before the first one is done.
    """
    # download of 512 KB bundle @ 30 KB/s takes ~17 s, that's more than three polls (every 5 s
    # during download)
    port = rate_limited_port('30k')

    config = adjust_config({'client': {'hawkbit_server': f'{hawkbit.host}:{port}'}})
    first_action = hawkbit.id['action']

    proc = run_pexpect(f'rauc-hawkbit-updater -c "{config}"')
    proc.expect('Start downloading: ')
    # hawkBit refuses the download of a dropped action, so let the transfer start first
    proc.expect(TIMEOUT, timeout=1)

    hawkbit.cancel_action(force=True)
    second_action = hawkbit.assign_target()
    hawkbit.cancel_action()

    # do not wait longer than 5 s (poll interval) + 3 s (processing margin)
    proc.expect(f'Received cancelation for action {second_action}', timeout=8)
    proc.expect('Action canceled.')
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=1)
    assert hawkbit.get_action(second_action)['status'] == 'canceled'

    third_action = hawkbit.assign_target()
    proc.expect(f'Deployment {first_action} is already in progress.', timeout=8)

    # first action is finished, although hawkBit is no longer interested in the result
    proc.expect('Software bundle installed successfully.')

    # third action is processed now: 30 s (poll interval) + ~17 s (download) + margin
    proc.expect('New software ready for download', timeout=35)
    proc.expect('Software bundle installed successfully.', timeout=30)
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=2)
    proc.terminate(force=True)
    proc.expect(EOF)

    assert hawkbit.get_action(third_action)['status'] == 'finished'

@pytest.mark.parametrize('resume', ('false', 'true'))
def test_cancel_aborts_download(hawkbit, adjust_config, bundle_assigned, rate_limited_port,
                                tmp_path, resume):
    """
    Assign distribution containing bundle to target. Run rauc-hawkbit-updater configured to
    communicate via rate-limited proxy with hawkBit. Cancel the assignment once the download
    started and make sure the running transfer is aborted instead of being completed, and that the
    abort is neither handled as a download error nor resumed.
    """
    # download of 512 KB bundle @ 5 KB/s takes ~102 s
    port = rate_limited_port('5k')

    config = adjust_config({
        'client': {
            'hawkbit_server': f'{hawkbit.host}:{port}',
            'resume_downloads': resume,
        }
    })

    proc = run_pexpect(f'rauc-hawkbit-updater -c "{config}"')
    proc.expect('Start downloading: ')
    proc.expect(TIMEOUT, timeout=1)

    hawkbit.cancel_action()

    # do not wait longer than 5 s (poll interval) + 3 s (processing margin)
    proc.expect(f'Received cancelation for action {hawkbit.id["action"]}', timeout=8)
    # far less than the rest of the download takes
    proc.expect('Action canceled.', timeout=5)
    assert b'Download failed' not in proc.before
    assert b'resuming download' not in proc.before
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=2)
    assert not (tmp_path / 'bundle.raucb').exists()
    proc.terminate(force=True)
    proc.expect(EOF)

    cancel = hawkbit.get_action()
    assert cancel['type'] == 'cancel'
    assert cancel['status'] == 'canceled'

@pytest.mark.parametrize('mode', ('download', 'streaming'))
def test_cancel_during_install(hawkbit, adjust_config, bundle_assigned, rauc_dbus_install_success,
                               mode):
    """
    Assign distribution containing bundle to target. Run rauc-hawkbit-updater and cancel the
    assignment once the installation started. Make sure the cancelation does not disrupt the
    installation.
    """
    config_params = {'client': {'stream_bundle': 'true'}} if mode == 'streaming' else {}
    config = adjust_config(config_params)

    proc = run_pexpect(f'rauc-hawkbit-updater -c "{config}"')
    proc.expect('MESSAGE: Installing: ')

    hawkbit.cancel_action()

    # wait for installation to finish
    proc.expect('Software bundle installed successfully.')
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=2)
    proc.terminate(force=True)
    proc.expect(EOF)

    cancel = hawkbit.get_action()
    assert cancel['type'] == 'update'
    assert cancel['status'] == 'finished'

    cancel_status = hawkbit.get_action_status()
    assert cancel_status[0]['type'] == 'finished'
    assert 'Software bundle installed successfully.' in cancel_status[0]['messages']

@pytest.mark.parametrize('mode', ('download', 'streaming'))
def test_cancel_after_lost_failure_feedback(hawkbit, adjust_config, bundle_assigned,
                                            refuse_feedback_port, rauc_dbus_install_failure, mode):
    """
    Assign distribution containing bundle to target. Run rauc-hawkbit-updater with a failing
    installation, configured to communicate via a proxy refusing deployment feedback. hawkBit does
    not get to know about the failure, so the action stays open. Cancel it and make sure the
    cancelation is acknowledged.
    """
    client_options = {'hawkbit_server': f'{hawkbit.host}:{refuse_feedback_port}'}
    if mode == 'streaming':
        client_options['stream_bundle'] = 'true'
    config = adjust_config({'client': client_options})

    proc = run_pexpect(f'rauc-hawkbit-updater -c "{config}"')
    proc.expect('Failed to report "Failed to install software bundle." feedback')

    hawkbit.cancel_action()

    # do not wait longer than 30 s (poll interval) + 5 s (processing margin)
    proc.expect(f'Received cancelation for action {hawkbit.id["action"]}', timeout=35)
    proc.expect('Action canceled.', timeout=5)
    # wait for feedback to arrive at hawkbit server
    proc.expect(TIMEOUT, timeout=2)
    proc.terminate(force=True)
    proc.expect(EOF)

    cancel = hawkbit.get_action()
    assert cancel['type'] == 'cancel'
    assert cancel['status'] == 'canceled'

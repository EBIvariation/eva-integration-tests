import os
import shutil
import subprocess

import yaml
from ebi_eva_common_pyutils.config import Configuration
from ebi_eva_internal_pyutils.metadata_utils import get_metadata_connection_handle
from ebi_eva_internal_pyutils.pg_utils import get_all_results_for_query

from tests.components.eva_submission.test_eva_submission import TestEvaSubmission
from utils.docker_utils import copy_files_to_container, copy_files_from_container, run_command_in_container
from utils.test_utils import run_quiet_command
from utils.test_with_docker_compose import log_on_failure


class TestEvaSubmissionValidation(TestEvaSubmission):
    def setUp(self):
        super().setUp()
        
        # create metadata xlsx file
        shutil.copyfile(
            os.path.join(self.resources_directory, 'metadata_files', 'EVA_Submission_v3.1.0_cpombe.xlsx'),
            self.metadata_xlsx
        )

        # copy all required file into container
        self.create_submission_dir_and_copy_files_to_container()

        self.eload_number = 1

    @log_on_failure
    def test_submission_with_new_metadata_spreadsheet(self):
        prepare_cmd = (
            f"docker exec {self.container_name} prepare_submission.py --submitter username --ftp_box 1 --eload {self.eload_number}"
        )

        # Run preparation from command line
        run_quiet_command("run eva_submission prepare_submission script", prepare_cmd)

        # get submission id from the table
        submission_id = self.get_submission_id_from_db(self.eload_number)

        log_file = f'{self.container_submission_dir}/{submission_id}/validation.out'
        self.container_log_files.append((self.container_name, log_file))
        validation_cmd = (
            f"docker exec {self.container_name} sh -c 'validate_submission.py --submission_id {submission_id} > {log_file} 2>&1'"
        )
        # Run validation from command line
        run_quiet_command("run eva_submission validate_submission script", validation_cmd)

        # copy validation output from docker
        copy_files_from_container(self.container_name, self.container_submission_dir, self.test_run_dir)

        # assert results
        submission_config_file = os.path.join(self.test_run_dir, f'{submission_id}',
                                              f'.{submission_id}_config.yml')
        self.assert_validation_pass_in_config(submission_config_file)

        self.assert_directory_structure(os.path.join(self.test_run_dir, f'{submission_id}'))

        config = Configuration(submission_config_file)
        submission_id = config.query('submission', 'submission_id')
        assert submission_id is not None
        self.assert_submission_processing_status_updated(submission_id, 'VALIDATION', 'SUCCESS')

        # the processing state is stored in the database as well as in the config
        self.assert_preparation_state_stored_in_db(submission_id, config)
        self.assert_validation_state_stored_in_db(submission_id, config)

    @log_on_failure
    def test_validation_with_tasks(self):
        prepare_cmd = (
            f"docker exec {self.container_name} prepare_submission.py --submitter username --ftp_box 1 "
            f"--eload {self.eload_number}"
        )

        # Run preparation from command line
        run_quiet_command("run eva_submission prepare_submission script", prepare_cmd)

        # get submission id from the table
        submission_id = self.get_submission_id_from_db(self.eload_number)

        validation_cmd = (
            f"docker exec {self.container_name} sh -c 'validate_submission.py --eload {self.eload_number} "
            f"--validation_tasks metadata_check structural_variant_check "
            f"> {self.container_submission_dir}/{submission_id}/validation.out'"
        )
        # Run validation from command line
        run_quiet_command("run eva_submission validate_submission script", validation_cmd)

        # copy validation output from docker
        copy_files_from_container(self.container_name, self.container_submission_dir, self.test_run_dir)

        # assert results
        eload_submission_file = os.path.join(self.test_run_dir, f'{submission_id}',
                                         f'.{submission_id}_config.yml')

        tasks = ['metadata_check', 'structural_variant_check']
        self.assert_validation_pass_in_config(eload_submission_file, tasks=tasks)
        self.assert_directory_structure(os.path.join(self.test_run_dir, f'{submission_id}'), tasks=tasks)

        config = Configuration(eload_submission_file)
        submission_id = config.query('submission', 'submission_id')
        assert submission_id is not None
        self.assert_submission_processing_status_updated(submission_id, 'VALIDATION', 'FAILURE')

    @log_on_failure
    def test_validation_with_eload_migrates_legacy_eload_directories(self):
        run_quiet_command("run eva_submission prepare_submission script",
                          f"docker exec {self.container_name} prepare_submission.py --submitter username "
                          f"--ftp_box 1 --eload {self.eload_number}")
        submission_id = self.get_submission_id_from_db(self.eload_number)

        # Put the directories back as they were before the ELOADs were replaced by submission ids:
        # a directory and a config named after the ELOAD, and no symlink
        eload_name = f'ELOAD_{self.eload_number}'
        for parent_dir in self.container_submission_parent_dirs:
            run_command_in_container(
                self.container_name,
                f"sh -c 'rm {parent_dir}/{eload_name} && mv {parent_dir}/{submission_id} {parent_dir}/{eload_name}"
                f" && ( [ ! -e {parent_dir}/{eload_name}/.{submission_id}_config.yml ] || "
                f"mv {parent_dir}/{eload_name}/.{submission_id}_config.yml {parent_dir}/{eload_name}/.{eload_name}_config.yml )'")
        assert not self.is_symlink_in_container(f'{self.container_submission_dir}/{eload_name}')

        validation_cmd = (f"docker exec {self.container_name} sh -c 'validate_submission.py --eload "
                          f"{self.eload_number} --validation_tasks metadata_check "
                          f"> /tmp/validation.out 2>&1'")
        run_quiet_command("run eva_submission validate_submission script with the eload", validation_cmd)

        # the legacy directory and config are now named after the submission id and the ELOAD is a symlink to it
        self.assert_eload_symlinks(self.eload_number, submission_id)
        for parent_dir in self.container_submission_parent_dirs:
            assert not self.is_symlink_in_container(f'{parent_dir}/{submission_id}')
        assert self.path_exists_in_container(
            f'{self.container_submission_dir}/{submission_id}/.{submission_id}_config.yml')
        assert not self.path_exists_in_container(
            f'{self.container_submission_dir}/{submission_id}/.{eload_name}_config.yml')
        assert len(self.get_processing_status_rows_from_db(submission_id, 'VALIDATION')) == 1

    @log_on_failure
    def test_validation_rejects_unknown_submission(self):
        result = subprocess.run(['docker', 'exec', self.container_name, 'validate_submission.py',
                                 '--submission_id', 'does-not-exist'],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert result.returncode == 1, result.stdout
        assert 'Could not resolve the requested submission' in result.stdout

    @log_on_failure
    def test_validation_tasks_results_are_not_overwritten(self):
        prepare_cmd = (f"docker exec {self.container_name} prepare_submission.py --submitter username --ftp_box 1 "
                       f"--eload {self.eload_number}")

        # Run preparation from command line
        run_quiet_command("run eva_submission prepare_submission script", prepare_cmd)

        # get submission id from the table
        submission_id = self.get_submission_id_from_db(self.eload_number)

        # Run first set of tasks
        validation_cmd = (
            f"docker exec {self.container_name} sh -c 'validate_submission.py --submission_id {submission_id} "
            f"--validation_tasks metadata_check structural_variant_check "
            f"> {self.container_submission_dir}/{submission_id}/validation.out'"
        )
        run_quiet_command("run eva_submission validate_submission script", validation_cmd)

        # Run the next set of tasks
        validation_cmd = (
            f"docker exec {self.container_name} sh -c 'validate_submission.py --submission_id {submission_id} "
            f"--validation_tasks vcf_check naming_convention_check "
            f"> {self.container_submission_dir}/{submission_id}/validation.out'"
        )
        run_quiet_command("run eva_submission validate_submission script", validation_cmd)

        # copy validation output from docker
        copy_files_from_container(self.container_name,
                                  self.container_submission_dir,
                                  self.test_run_dir)
        # assert results
        submission_config_file = os.path.join(self.test_run_dir, f'{submission_id}',
                                         f'.{submission_id}_config.yml')
        tasks = ['vcf_check', 'metadata_check', 'structural_variant_check', 'naming_convention_check']
        self.assert_validation_pass_in_config(submission_config_file, tasks=tasks)
        self.assert_directory_structure(os.path.join(self.test_run_dir, f'{submission_id}'), tasks=tasks)

        config = Configuration(submission_config_file)
        submission_id = config.query('submission', 'submission_id')
        assert submission_id is not None
        self.assert_submission_processing_status_updated(submission_id, 'VALIDATION', 'FAILURE')

    @log_on_failure
    def test_validation_crash_records_status(self):
        # Run preparation from command line
        prepare_cmd = (f"docker exec {self.container_name} prepare_submission.py --submitter username --ftp_box 1 "
                       f"--eload {self.eload_number}")
        run_quiet_command("run eva_submission prepare_submission script", prepare_cmd)


        # get submission id from the table
        submission_id = self.get_submission_id_from_db(self.eload_number)

        # Delete the metadata json so it can't be found
        metadata_filepath = os.path.join(self.container_submission_dir, f'{submission_id}',
                                         '10_submitted/metadata_file/eva_sub_cli_metadata.json')
        run_command_in_container(self.container_name, f'rm {metadata_filepath}')

        # Run validation
        validation_cmd = (
            f"docker exec {self.container_name} sh -c 'validate_submission.py --submission_id {submission_id} "
            f"--validation_tasks metadata_check structural_variant_check"
            f"> {self.container_submission_dir}/{submission_id}/validation.out'"
        )
        try:
            run_quiet_command("run eva_submission validate_submission script", validation_cmd)
            # command should crash so we don't get here
            assert False
        except subprocess.CalledProcessError:
            # copy validation output from docker
            copy_files_from_container(self.container_name, self.container_submission_dir, self.test_run_dir)
            # assert results
            submission_config_file = os.path.join(self.test_run_dir, f'{submission_id}',
                                             f'.{submission_id}_config.yml')
            config = Configuration(submission_config_file)
            submission_id = config.query('submission', 'submission_id')
            assert submission_id is not None
            self.assert_submission_processing_status_updated(submission_id, 'VALIDATION', 'FAILURE')

    @log_on_failure
    def test_validation_with_submission_id(self):
        prepare_cmd = (
            f"docker exec {self.container_name} prepare_submission.py --submitter username --ftp_box 1 --eload {self.eload_number}"
        )
        # Run preparation from command line
        run_quiet_command("run eva_submission prepare_submission script", prepare_cmd)

        # Get submission ID from DB
        submission_id = self.get_submission_id_from_db(self.eload_number)

        log_file = f'{self.container_submission_dir}/{submission_id}/validation.out'
        self.container_log_files.append((self.container_name, log_file))
        validation_cmd = (
            f"docker exec {self.container_name} sh -c 'validate_submission.py --submission_id {submission_id} > {log_file} 2>&1'"
        )
        # Run validation from command line
        run_quiet_command("run eva_submission validate_submission script", validation_cmd)

        # copy validation output from docker
        copy_files_from_container(self.container_name, self.container_submission_dir, self.test_run_dir)
        # assert results
        submission_config_file = os.path.join(self.test_run_dir, f'{submission_id}',
                                         f'.{submission_id}_config.yml')
        self.assert_validation_pass_in_config(submission_config_file)
        self.assert_directory_structure(os.path.join(self.test_run_dir, f'{submission_id}'))
        self.assert_submission_processing_status_updated(submission_id, 'VALIDATION', 'SUCCESS')

        # the processing state is stored in the database as well as in the config
        config = Configuration(submission_config_file)
        self.assert_preparation_state_stored_in_db(submission_id, config)
        self.assert_validation_state_stored_in_db(submission_id, config)

    def create_submission_dir_and_copy_files_to_container(self):
        vcf_file = os.path.join(self.vcf_files_dir, 'vcf_file_ASM294v2.vcf')
        copy_files_to_container(self.container_name, self.container_ftp_submission_dir, vcf_file)
        if self.metadata_xlsx:
            copy_files_to_container(self.container_name, self.container_ftp_submission_dir, self.metadata_xlsx)

        # Prepare reference genome
        copy_files_to_container(self.container_name, self.container_reference_genome_dir,
                                os.path.join(self.assembly_reports_dir, 'GCA_000002945.2_assembly_report.txt'))
        copy_files_to_container(self.container_name, self.container_reference_genome_dir,
                                os.path.join(self.fasta_files_dir, 'GCA_000002945.2.fa'))

    def assert_validation_pass_in_config(self, eload_config_yml, tasks=[
        'vcf_check', 'assembly_check', 'metadata_check', 'sample_check', 'structural_variant_check',
        'naming_convention_check'
    ]):
        # Check that the config file exists
        assert os.path.isfile(eload_config_yml)
        config = Configuration(eload_config_yml)
        # Check that each validation does pass
        for check in tasks:
            print(check)
            print(config.query('validation'))
            print(config.query('validation', check))
            print(config.query('validation', check, 'pass'))
            assert config.query('validation', check,
                                'pass'), f'{check} is not present or valid in the configuration file'

    def assert_directory_structure(self, eload_folder, tasks=[
        'vcf_check', 'assembly_check', 'metadata_check', 'sample_check', 'structural_variant_check',
        'naming_convention_check'
    ]):
        # Check that the eva-sub-cli output file have been copied to the 13_validation folder
        report_txt = os.path.join(eload_folder, '13_validation', 'eva_sub_cli', 'validation_submission_dir',
                                  'validation_output', 'report.txt')
        assert os.path.isfile(report_txt)
        result_yaml = os.path.join(eload_folder, '13_validation', 'eva_sub_cli', 'validation_submission_dir',
                                   'validation_results.yaml')
        assert os.path.isfile(result_yaml)
        with open(result_yaml) as open_file:
            cli_results = yaml.safe_load(open_file)
        if 'assembly_check' in tasks:
            assembly_report_path = cli_results['assembly_check']['vcf_file_ASM294v2.vcf']['report_path'].replace(
                self.container_submission_dir, self.test_run_dir)
            assert os.path.isfile(assembly_report_path)
        if 'metadata_check' in tasks:
            metadata_report_path = cli_results['metadata_check']['json_report_path'].replace(
                self.container_submission_dir, self.test_run_dir)
            assert os.path.isfile(metadata_report_path)
